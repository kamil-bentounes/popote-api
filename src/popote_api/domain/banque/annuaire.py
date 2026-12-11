"""L'annuaire des banques proposé à l'écran : regroupement par groupe, recherche, pages par clé (B5, N1).

Le prestataire rend une entrée par établissement ; un groupe (« Caisse d'Épargne ») en compte souvent une
par caisse. La racine montre chaque groupe en une entrée qui compte ses caisses, et `?group=` les liste :
l'écran demande la caisse seulement quand le groupe en a plus d'une. Un groupe d'une seule caisse se montre
sous le nom de la caisse, celui que `POST /budget/bank-authorizations` attend.

Seules les banques que la base peut garder sont proposées : un nom de 1 à 120 caractères (colonne
`aspsp_name`), le pays demandé. Un nom de groupe trop long ne se désigne pas : ses caisses restent, chacune
pour elle-même.
"""

import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TypeIs

from popote_api.infra.banque import BanqueDeLaListe
from popote_api.infra.banque_liste import PAYS
from popote_api.pagination import TEXTE_MAX, Page, Position, Tri, construit_page, lire_curseur

NOM_MAX = 120
TRI_DE_LA_RACINE = Tri("banques", "cle", "texte")
TRI_D_UN_GROUPE = Tri("caisses", "cle", "texte")
_ESPACE_DE_NOMS = uuid.UUID("6f1c2a52-6c3e-4d0b-9a57-2b8d0f8e5a11")


@dataclass(frozen=True, slots=True)
class Entree:
    """Une ligne de l'annuaire. `group` : le groupe de l'entrée, `None` pour une banque seule."""

    name: str
    country: str
    group: str | None
    entities_count: int
    cle: str
    identifiant: uuid.UUID


def replie(texte: str) -> str:
    """Le texte comparé : sans accent, sans casse, la ponctuation tenue pour une espace."""
    sans_accent = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", texte.casefold())
        if not unicodedata.combining(caractere)
    )
    mots = "".join(caractere if caractere.isalnum() else " " for caractere in sans_accent)
    return " ".join(mots.split())


def _entree(name: str, group: str | None, entities_count: int, *, genre: str) -> Entree:
    # La clé de tri est bornée comme tout texte de curseur ; l'identifiant départage deux clés égales.
    return Entree(
        name=name,
        country=PAYS,
        group=group,
        entities_count=entities_count,
        cle=replie(name)[:TEXTE_MAX],
        identifiant=uuid.uuid5(_ESPACE_DE_NOMS, f"{genre}\x1f{PAYS}\x1f{group or ''}\x1f{name}"),
    )


def _gardable(nom: str | None) -> TypeIs[str]:
    return nom is not None and 1 <= len(nom) <= NOM_MAX


def _par_groupe(liste: Iterable[BanqueDeLaListe]) -> tuple[list[str], dict[str, list[str]]]:
    # Des dictionnaires pour ordre et unicité : le prestataire peut répéter une entrée.
    seules: dict[str, None] = {}
    groupes: defaultdict[str, dict[str, None]] = defaultdict(dict)
    for banque in liste:
        if banque.country != PAYS or not _gardable(banque.name):
            continue
        if _gardable(banque.group):
            groupes[banque.group][banque.name] = None
        else:
            seules[banque.name] = None
    return list(seules), {nom: list(caisses) for nom, caisses in groupes.items()}


def _contient(recherche: str, *noms: str) -> bool:
    return any(recherche in replie(nom) for nom in noms)


def entrees(liste: Sequence[BanqueDeLaListe], *, groupe: str | None, recherche: str | None) -> list[Entree]:
    """Les entrées de la racine (`groupe` absent) ou les caisses d'un groupe, filtrées et triées."""
    cherche = replie(recherche or "")
    seules, groupes = _par_groupe(liste)
    if groupe is not None:
        caisses = groupes.get(groupe, [])
        retenues = [_entree(nom, groupe, 1, genre="caisse") for nom in caisses if _contient(cherche, nom)]
    else:
        retenues = [_entree(nom, None, 1, genre="banque") for nom in seules if _contient(cherche, nom)]
        for nom_du_groupe, caisses in groupes.items():
            if not _contient(cherche, nom_du_groupe, *caisses):
                continue
            if len(caisses) == 1:
                retenues.append(_entree(caisses[0], nom_du_groupe, 1, genre="caisse"))
            else:
                retenues.append(_entree(nom_du_groupe, nom_du_groupe, len(caisses), genre="groupe"))
    return sorted(retenues, key=lambda entree: (entree.cle, entree.identifiant))


def page(retenues: Sequence[Entree], curseur: str | None, limite: int, *, groupe: str | None) -> Page[Entree]:
    """La page qui suit `curseur` : les entrées strictement après sa position, comme le ferait un `where`."""
    tri = TRI_D_UN_GROUPE if groupe is not None else TRI_DE_LA_RACINE
    position = lire_curseur(tri, curseur)
    suite = [
        entree
        for entree in retenues
        if position is None or (entree.cle, entree.identifiant) > (str(position.cle), position.identifiant)
    ]
    return construit_page(
        suite[: limite + 1], limite, tri, lambda entree: Position(entree.cle, entree.identifiant)
    )
