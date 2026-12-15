"""L'annuaire des banques proposé à l'écran : regroupement par groupe, recherche, pages par clé (B5, N1).

Le prestataire rend une entrée par établissement ; un groupe (« Caisse d'Épargne ») en compte souvent une
par caisse. La racine montre chaque groupe en une entrée qui compte ses caisses, et `?group=` les liste :
l'écran demande la caisse seulement quand le groupe en a plus d'une. Un groupe d'une seule caisse se montre
sous le nom de la caisse, celui que `POST /budget/bank-authorizations` attend. En production, le prestataire
ne donne pas de groupe aux caisses régionales : une banque sans groupe qui en nomme une courante (« Crédit
Agricole Alpes Provence ») rejoint le groupe de celle-ci quand elle n'y est pas seule.

Les banques courantes viennent d'abord, dans l'ordre de `COURANTES`, puis toutes les autres par ordre
alphabétique : l'écran ne montre que les premières, l'ordre est celui de l'API.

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
from popote_api.pagination import (
    TEXTE_MAX,
    Page,
    TriCompose,
    encode_curseur_compose,
    lire_curseur_compose,
)

NOM_MAX = 120
TRI_DE_LA_RACINE = TriCompose("banques", ("entier", "texte", "uuid"))
TRI_D_UN_GROUPE = TriCompose("caisses", ("entier", "texte", "uuid"))
_ESPACE_DE_NOMS = uuid.UUID("6f1c2a52-6c3e-4d0b-9a57-2b8d0f8e5a11")
# Par nombre de clients en France ; une banque qui a changé de nom garde le rang des deux.
COURANTES: tuple[tuple[str, ...], ...] = (
    ("Crédit Agricole",),
    ("BNP Paribas",),
    ("Société Générale",),
    ("Caisse d'Épargne",),
    ("Banque Populaire",),
    ("Crédit Mutuel",),
    ("CIC",),
    ("La Banque Postale",),
    ("LCL",),
    ("BoursoBank", "Boursorama"),
)


@dataclass(frozen=True, slots=True)
class Entree:
    """Une ligne de l'annuaire. `group` : le groupe de l'entrée, `None` pour une banque seule."""

    name: str
    country: str
    group: str | None
    entities_count: int
    rang: int
    cle: str
    identifiant: uuid.UUID

    @property
    def position(self) -> tuple[int, str, uuid.UUID]:
        return (self.rang, self.cle, self.identifiant)


def replie(texte: str) -> str:
    """Le texte comparé : sans accent, sans casse, la ponctuation tenue pour une espace."""
    sans_accent = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", texte.casefold())
        if not unicodedata.combining(caractere)
    )
    mots = "".join(caractere if caractere.isalnum() else " " for caractere in sans_accent)
    return " ".join(mots.split())


_RANGS = {replie(nom): rang for rang, noms in enumerate(COURANTES) for nom in noms}


def _courante(nom: str) -> int | None:
    """Le rang de la banque courante que `nom` désigne, seul ou suivi d'autres mots."""
    mots = replie(nom).split(" ")
    debuts = (" ".join(mots[:longueur]) for longueur in range(len(mots), 0, -1))
    return next((_RANGS[debut] for debut in debuts if debut in _RANGS), None)


def _rang(nom: str) -> int:
    """Le rang de la banque courante que `nom` désigne ; sinon après elles."""
    rang = _courante(nom)
    return len(COURANTES) if rang is None else rang


def _entree(name: str, group: str | None, entities_count: int, *, genre: str) -> Entree:
    # Une caisse prend le rang de son groupe. La clé de tri est bornée comme tout texte de curseur ;
    # l'identifiant départage deux clés égales.
    return Entree(
        name=name,
        country=PAYS,
        group=group,
        entities_count=entities_count,
        rang=_rang(group or name),
        cle=replie(name)[:TEXTE_MAX],
        identifiant=uuid.uuid5(_ESPACE_DE_NOMS, f"{genre}\x1f{PAYS}\x1f{group or ''}\x1f{name}"),
    )


def _gardable(nom: str | None) -> TypeIs[str]:
    return nom is not None and 1 <= len(nom) <= NOM_MAX


def _par_groupe(liste: Iterable[BanqueDeLaListe]) -> tuple[list[str], dict[str, list[str]]]:
    # Des dictionnaires pour ordre et unicité : le prestataire peut répéter une entrée.
    seules: dict[str, None] = {}
    groupes: defaultdict[str, dict[str, None]] = defaultdict(dict)
    d_une_courante: defaultdict[str, dict[str, None]] = defaultdict(dict)
    for banque in liste:
        if banque.country != PAYS or not _gardable(banque.name):
            continue
        if _gardable(banque.group):
            groupes[banque.group][banque.name] = None
        elif (rang := _courante(banque.name)) is not None:
            d_une_courante[COURANTES[rang][0]][banque.name] = None
        else:
            seules[banque.name] = None
    for courante, caisses in d_une_courante.items():
        if len(caisses) > 1 or courante in groupes:
            groupes[courante].update(caisses)
        else:
            seules.update(caisses)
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
    return sorted(retenues, key=lambda entree: entree.position)


def page(retenues: Sequence[Entree], curseur: str | None, limite: int, *, groupe: str | None) -> Page[Entree]:
    """La page qui suit `curseur` : les entrées strictement après sa position, comme le ferait un `where`."""
    tri = TRI_D_UN_GROUPE if groupe is not None else TRI_DE_LA_RACINE
    apres = lire_curseur_compose(tri, curseur)
    suite = [entree for entree in retenues if apres is None or entree.position > apres]
    lues = suite[:limite]
    dernier = encode_curseur_compose(tri, lues[-1].position) if len(suite) > limite else None
    return Page(items=lues, next_cursor=dernier)
