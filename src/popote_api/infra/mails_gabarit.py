"""La mise en page des mails au style « Jeu » : du HTML et du texte tirés d'un même contenu. Pur, sans réseau.

Aucun suivi : une seule image (la marmite, à une adresse constante), pas de pixel, pas de lien redirigé.
Le mail reste lisible sans image : la couleur du bandeau et le texte alternatif suffisent. Toute valeur
insérée dans le HTML passe par `_echappe`, la seule porte vers le balisage.

Palette copiée de `.design/systeme/jetons.css` du dépôt `popote-web` (commit 08d4fb4). Chaque cellule porte sa
couleur de fond ET sa couleur de texte : un client qui inverse en partie les couleurs ne laisse pas un
texte sombre sur un fond sombre.
"""

import html
import re
import textwrap
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import urlsplit

from popote_api.config import HOTES_LOCAUX

ENCRE: Final = "#2A1A4A"
CREME: Final = "#FFF3D9"
PAPIER: Final = "#FFFFFF"
GRIS: Final = "#65568A"
LILAS_PALE: Final = "#EEE7FF"
JAUNE: Final = "#FFC62E"
SOLEIL: Final = "#FFD75E"
ROSE: Final = "#FF8FC7"
CIEL: Final = "#77A8FF"
FOND_SOMBRE: Final = "#160D28"
GRIS_CLAIR: Final = "#CFC4EE"

Bandeau = Literal["rose", "soleil", "ciel"]
COULEUR_DU_BANDEAU: Final[dict[str, str]] = {"rose": ROSE, "soleil": SOLEIL, "ciel": CIEL}

# Chaque paire (fond, texte) du rendu : le test de contraste les parcourt toutes.
PAIRES_CLAIRES: Final = (
    (LILAS_PALE, GRIS),
    (PAPIER, ENCRE),
    (PAPIER, GRIS),
    (ROSE, ENCRE),
    (SOLEIL, ENCRE),
    (CIEL, ENCRE),
    (JAUNE, ENCRE),
)
PAIRES_SOMBRES: Final = (
    (FOND_SOMBRE, GRIS_CLAIR),
    (ENCRE, CREME),
    (ENCRE, GRIS_CLAIR),
    (ROSE, ENCRE),
    (SOLEIL, ENCRE),
    (CIEL, ENCRE),
    (JAUNE, ENCRE),
)

CHEMIN_DE_LA_MARMITE: Final = "/mails/marmite.png"
TEXTE_DE_LA_MARMITE: Final = "Popote, la petite marmite"
COTE_DE_LA_MARMITE: Final = 120
LARGEUR_DU_TEXTE: Final = 72
CHEMINS_DES_BOUTONS: Final = frozenset({"/compte", "/foyer", "/sans-foyer"})
# Un client de messagerie peut casser le bouton (lien réécrit, tableau aplati) : le lien reste à copier.
PHRASE_DU_LIEN_EN_CLAIR: Final = "Le bouton ne marche pas\u202f? Copie ce lien\u00a0:"

_ESPACE_A_RENDRE_FINE: Final = re.compile(r" ([?!;»])")

# Entre apostrophes : la liste s'écrit dans un attribut `style="…"`.
_POLICES: Final = "'Nunito', 'Trebuchet MS', 'Segoe UI', Arial, sans-serif"


@dataclass(frozen=True, slots=True)
class Bouton:
    libelle: str
    lien: str


@dataclass(frozen=True, slots=True)
class Contenu:
    """Ce qu'un mail dit : un titre, des paragraphes (le `\\n` fait un retour à la ligne), une valeur mise en
    avant (le code), un seul bouton et une note."""

    bandeau: Bandeau
    titre: str
    paragraphes: tuple[str, ...]
    mis_en_avant: str | None = None
    bouton: Bouton | None = None
    note: str | None = None


def lien_de_bouton(origine: str | None, chemin: str) -> str | None:
    """`<origine><chemin>` ; `None` sans origine publique (sans bouton)."""
    if chemin not in CHEMINS_DES_BOUTONS:
        raise ValueError("Bouton : chemin hors de la liste fermée.")
    return None if origine is None else f"{origine}{chemin}"


def lien_d_action_admis(lien: str) -> bool:
    """`https://`, ou `http://` vers l'hôte local seulement : jamais `javascript:` ni `data:`."""
    try:
        parties = urlsplit(lien)
    except ValueError:
        return False
    if not parties.netloc or "@" in parties.netloc or any(c.isspace() or c in '<>"\\' for c in lien):
        return False
    return parties.scheme == "https" or (
        parties.scheme == "http" and (parties.hostname or "") in HOTES_LOCAUX
    )


def typographie(texte: str) -> str:
    """Les espaces insécables du français : fine dans les guillemets et devant ? ! ; », pleine devant :.

    Une espace ordinaire laisse le pliage du texte (ou le client de messagerie) mettre la ponctuation seule en
    tête de ligne."""
    texte = _ESPACE_A_RENDRE_FINE.sub("\u202f\\1", texte)
    return texte.replace(" :", "\u00a0:").replace("« ", "«\u202f")


def _echappe(valeur: str) -> str:
    return html.escape(valeur, quote=True)


def _texte(valeur: str) -> str:
    return _echappe(typographie(valeur))


def _paragraphe(texte: str) -> str:
    return _texte(texte).replace("\n", "<br>")


def rend_le_html(contenu: Contenu, origine: str | None) -> str:
    """Le mail complet. `origine` : celle du front (`public_base_url`) ; sans elle, ni image ni bouton."""
    if contenu.bouton is not None and not lien_d_action_admis(contenu.bouton.lien):
        raise ValueError("Bouton : lien refusé (https, ou http vers l'hôte local seulement).")
    fond = COULEUR_DU_BANDEAU[contenu.bandeau]
    marmite = ""
    if origine is not None:
        marmite = (
            f'<img src="{_echappe(origine + CHEMIN_DE_LA_MARMITE)}" alt="{_echappe(TEXTE_DE_LA_MARMITE)}" '
            f'width="{COTE_DE_LA_MARMITE}" height="{COTE_DE_LA_MARMITE}" '
            'style="display:block;margin:0 auto 8px auto;border:0;">'
        )
    corps = [
        f'<h1 style="margin:0 0 12px 0;font:800 26px/1.2 {_POLICES};color:{ENCRE};" class="encre">'
        f"{_texte(contenu.titre)}</h1>"
    ]
    corps += [
        f'<p style="margin:0 0 14px 0;font:600 16px/1.5 {_POLICES};color:{ENCRE};" class="encre">'
        f"{_paragraphe(paragraphe)}</p>"
        for paragraphe in contenu.paragraphes
    ]
    if contenu.mis_en_avant is not None:
        corps.append(
            f'<p style="margin:0 0 18px 0;padding:12px;text-align:center;font:800 36px/1.1 {_POLICES};'
            f"letter-spacing:6px;color:{ENCRE};background-color:{SOLEIL};border:3px solid {ENCRE};"
            f'border-radius:18px;">{_echappe(contenu.mis_en_avant)}</p>'
        )
    if contenu.bouton is not None:
        lien = _echappe(contenu.bouton.lien)
        corps.append(
            f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" align="center" '
            f'style="margin:0 auto 12px auto;"><tr><td align="center" bgcolor="{JAUNE}" '
            f'style="background-color:{JAUNE};color:{ENCRE};border:3px solid {ENCRE};border-radius:22px;'
            f'box-shadow:0 5px 0 {ENCRE};"><a href="{lien}" style="display:block;padding:14px 28px;'
            f'font:800 19px/1.2 {_POLICES};color:{ENCRE};text-decoration:none;">'
            f"{_texte(contenu.bouton.libelle)}</a></td></tr></table>"
            f'<p style="margin:0 0 14px 0;font:600 12px/1.4 {_POLICES};color:{GRIS};text-align:center;'
            f'word-break:break-all;" class="gris">{_echappe(PHRASE_DU_LIEN_EN_CLAIR)}<br>{lien}</p>'
        )
    if contenu.note is not None:
        corps.append(
            f'<p style="margin:0;font:700 14px/1.4 {_POLICES};color:{GRIS};text-align:center;" class="gris">'
            f"{_paragraphe(contenu.note)}</p>"
        )
    return (
        "<!doctype html>\n"
        '<html lang="fr">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        '<meta name="supported-color-schemes" content="light dark">\n'
        f"<title>{_texte(contenu.titre)}</title>\n"
        "<style>\n"
        "@media (prefers-color-scheme: dark) {\n"
        f"  .page {{ background-color: {FOND_SOMBRE} !important; }}\n"
        f"  .carte {{ background-color: {ENCRE} !important; border-color: {CREME} !important; }}\n"
        f"  .encre {{ color: {CREME} !important; }}\n"
        f"  .gris {{ color: {GRIS_CLAIR} !important; }}\n"
        "}\n"
        "@media (max-width: 620px) { .carte { width: 100% !important; } }\n"
        "</style>\n</head>\n"
        f'<body class="page" bgcolor="{LILAS_PALE}" style="margin:0;padding:0;background-color:{LILAS_PALE};'
        f'color:{GRIS};">\n'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="page" '
        f'bgcolor="{LILAS_PALE}" style="background-color:{LILAS_PALE};"><tr><td align="center" '
        'style="padding:16px 8px;">\n'
        f'<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" class="carte" '
        f'bgcolor="{PAPIER}" style="width:600px;max-width:100%;background-color:{PAPIER};'
        f'border:3px solid {ENCRE};border-radius:26px;box-shadow:0 7px 0 {ENCRE};">\n'
        f'<tr><td align="center" bgcolor="{fond}" style="background-color:{fond};color:{ENCRE};'
        f'padding:20px 16px;border-radius:22px 22px 0 0;border-bottom:3px solid {ENCRE};">'
        f'{marmite}<span style="font:800 28px/1.2 {_POLICES};color:{ENCRE};">Popote</span></td></tr>\n'
        f'<tr><td bgcolor="{PAPIER}" class="carte" style="background-color:{PAPIER};color:{ENCRE};'
        f'padding:24px 24px 28px 24px;border-radius:0 0 22px 22px;">\n'
        + "\n".join(corps)
        + "\n</td></tr>\n</table>\n</td></tr></table>\n</body>\n</html>\n"
    )


def rend_le_texte(contenu: Contenu) -> str:
    """Le même mail en texte, sans perte : le code, le lien en clair, la note. Lignes de 72 caractères au
    plus, sauf un lien (jamais coupé)."""
    blocs = ["Popote", typographie(contenu.titre)]
    blocs += [enroule(paragraphe) for paragraphe in contenu.paragraphes]
    if contenu.mis_en_avant is not None:
        blocs.append(contenu.mis_en_avant)
    if contenu.bouton is not None:
        blocs.append(f"{typographie(contenu.bouton.libelle + ' :')}\n{contenu.bouton.lien}")
    if contenu.note is not None:
        blocs.append(enroule(contenu.note))
    return "\n\n".join(blocs) + "\n"


def enroule(paragraphe: str) -> str:
    """Coupe chaque ligne à 72 caractères, sans jamais couper un mot ni un lien, ni séparer un mot de sa
    ponctuation (`typographie`)."""
    return "\n".join(
        textwrap.fill(typographie(ligne), LARGEUR_DU_TEXTE, break_long_words=False, break_on_hyphens=False)
        for ligne in paragraphe.split("\n")
    )
