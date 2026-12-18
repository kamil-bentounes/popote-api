"""Le classement d'une opération du compte joint : pur, déterministe, sans base ni horloge (D10, D31).

Dans cet ordre, la première réponse gagne : (1) une règle retenue ; (2) une charge fixe, au centime près et
par un mot de son libellé ; (3) un virement attendu ; (4) le dictionnaire public de commerçants (estimé) ;
(5) « À toi de dire ». Un libellé est une donnée : il sert à comparer des mots, jamais à décider autre chose,
jamais à être journalisé. Le sens compte (D31) : un poste ou une charge fixe ne rangent qu'un débit, un
virement qu'un crédit. Le dictionnaire ne lit jamais un virement : son motif est écrit par une personne, et
« VIR SEPA EMIS VERS SAM COURSES CARREFOUR » n'est pas un passage en caisse ; un virement émis ne se range
que par une règle ou une charge fixe, sinon la personne le range.

Un compte perso (D41) se classe par `classe_le_perso` : les mêmes étages sur les règles et les charges
« à moi » de son titulaire ; un débit qu'aucune n'explique mais qui ressemble à une dépense du foyer reçoit
la question « C'était pour le foyer ? » sans étiquette ; une enseigne du dictionnaire sans poste « à moi »
est « Pas prévu ».
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from popote_api.domain.budget.commercants import COMMERCANTS

LONGUEUR_MAX_DU_MOTIF: Final = 60
MOTS_SANS_SENS: Final = frozenset(
    {
        "de", "du", "des", "la", "le", "les", "et", "au", "aux", "en", "sa", "ses", "un", "une",
        "carte", "cb", "bancaire", "prlv", "prelevement", "sepa", "paiement", "vir", "virement", "compte",
        "assurance", "contrat", "client", "clients", "facture", "frais",
    }
)  # fmt: skip
# Comme `nettoyage._TRANSFER` : les mots qui font d'une opération un virement.
MOTS_DE_VIREMENT: Final = frozenset({"vir", "virt", "virement"})
_MOT: Final = re.compile(r"[a-z0-9]+")
_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}([/-]\d{2,4})?")
_NOMBRE_LONG: Final = re.compile(r"\d{4,}")
_MOIS: Final = frozenset(
    {
        "janvier", "fevrier", "mars", "avril", "mai", "juin",
        "juillet", "aout", "septembre", "octobre", "novembre", "decembre",
    }
)  # fmt: skip

Genre = Literal["post", "fixed", "transfer", "advance_refund", "not_shared", "unplanned", "other"]
Resultat = Literal[
    "post", "fixed", "transfer", "advance_refund", "not_shared", "unplanned", "other", "to_tell"
]


@dataclass(frozen=True)
class Operation:
    label: str
    amount_cents: int  # signé : négatif pour un débit


@dataclass(frozen=True)
class Regle:
    id: UUID
    pattern: str
    target_kind: Genre
    charge_id: UUID | None = None
    seat_id: UUID | None = None


@dataclass(frozen=True)
class ChargeDuFoyer:
    id: UUID
    label: str
    code: str | None
    nature: Literal["fixed", "post"]
    amount_cents: int


@dataclass(frozen=True)
class VirementAttendu:
    seat_id: UUID
    seat_name: str
    remaining_cents: int


@dataclass(frozen=True)
class Classement:
    """Ce que le classeur propose : une étiquette (`kind`, `ref`), estimée ou non, ou `to_tell`."""

    kind: Resultat
    ref: UUID | None = None
    estimated: bool = False
    rule_id: UUID | None = None
    question: Literal["whose_transfer", "for_household"] | None = None


A_TOI_DE_DIRE: Final = Classement("to_tell")
POUR_LE_FOYER: Final = Classement("to_tell", question="for_household")


def normalise(libelle: str) -> str:
    """Les mots d'un libellé : minuscules, sans accent, sans dates, références ni longs nombres."""
    ligature = libelle.replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")
    sans_accent = unicodedata.normalize("NFKD", ligature).encode("ascii", "ignore").decode("ascii").lower()
    sans_date = _DATE.sub(" ", sans_accent)
    mots = [m for m in _MOT.findall(sans_date) if not _est_une_reference(m)]
    return " ".join(mots)


def motif(libelle: str) -> str:
    """Le motif à retenir pour un libellé : ses mots normalisés, coupés au mot près à 60 caractères.

    Les mois en lettres qui le finissent (« VIREMENT AVRIL », « LOYER MARS 2026 ») partent : ils changent
    d'une fois à l'autre, comme une date, et la règle doit resservir le mois suivant. Un mois reste quand rien
    ne compte avant lui : c'est peut-être un prénom (« VIR SEPA AVRIL »), et « vir sepa » rangerait tout
    virement.
    """
    retenus: list[str] = []
    for mot in normalise(libelle).split():
        if len(" ".join([*retenus, mot])) > LONGUEUR_MAX_DU_MOTIF:
            break
        retenus.append(mot)
    while retenus and retenus[-1] in _MOIS and _mots_utiles(" ".join(retenus[:-1])):
        retenus.pop()
    return " ".join(retenus)


def _est_une_reference(mot: str) -> bool:
    if _NOMBRE_LONG.fullmatch(mot):
        return True
    chiffres = sum(c.isdigit() for c in mot)
    return len(mot) >= 5 and chiffres >= 3 and any(c.isalpha() for c in mot)


def _contient(mots: list[str], motif: list[str]) -> bool:
    n = len(motif)
    return n > 0 and any(mots[i : i + n] == motif for i in range(len(mots) - n + 1))


def classe(
    operation: Operation,
    regles: list[Regle],
    charges: list[ChargeDuFoyer],
    virements_attendus: list[VirementAttendu],
) -> Classement:
    """Propose l'étiquette d'une opération du compte joint, ou « À toi de dire »."""
    mots = normalise(operation.label).split()
    debit = operation.amount_cents < 0
    if operation.amount_cents == 0:
        return A_TOI_DE_DIRE
    return (
        _par_une_regle(mots, debit, regles, charges, virements_attendus)
        or (_par_une_charge_fixe(mots, operation.amount_cents, charges) if debit else None)
        or (_par_un_virement(mots, operation.amount_cents, virements_attendus) if not debit else None)
        or (_par_le_dictionnaire(mots, charges) if debit else None)
        or A_TOI_DE_DIRE
    )


def _par_une_regle(
    mots: list[str],
    debit: bool,
    regles: list[Regle],
    charges: list[ChargeDuFoyer],
    virements: list[VirementAttendu],
) -> Classement | None:
    natures = {c.id: c.nature for c in charges}
    places = {v.seat_id for v in virements}
    candidates = [
        r
        for r in regles
        if _contient(mots, r.pattern.split())
        and _sens_permis(r.target_kind, debit)
        and _cible_connue(r, natures, places)
    ]
    if not candidates:
        return None
    # La plus précise (le motif le plus long) ; à égalité, l'identifiant : l'ordre de la liste ne compte pas.
    r = max(candidates, key=lambda x: (len(x.pattern), str(x.id)))
    return Classement(r.target_kind, r.charge_id or r.seat_id, rule_id=r.id)


def _sens_permis(genre: Genre, debit: bool) -> bool:
    if genre == "transfer":
        return not debit
    return debit if genre in {"post", "fixed", "advance_refund"} else True


def _cible_connue(regle: Regle, natures: dict[UUID, Literal["fixed", "post"]], places: set[UUID]) -> bool:
    """Une règle vers une charge (de sa nature) ou une place que les listes données n'ont pas est ignorée."""
    if regle.target_kind in {"post", "fixed"}:
        return regle.charge_id is not None and natures.get(regle.charge_id) == regle.target_kind
    return regle.target_kind != "transfer" or regle.seat_id in places


def _mots_utiles(texte: str) -> set[str]:
    return {m for m in normalise(texte).split() if len(m) >= 3 and m not in MOTS_SANS_SENS}


def _par_une_charge_fixe(mots: list[str], montant: int, charges: list[ChargeDuFoyer]) -> Classement | None:
    communs = {
        c.id: len(_mots_utiles(c.label) & set(mots))
        for c in charges
        if c.nature == "fixed" and c.amount_cents == -montant
    }
    meilleurs = [i for i, n in communs.items() if n > 0 and n == max(communs.values())]
    return Classement("fixed", meilleurs[0]) if len(meilleurs) == 1 else None


def _par_un_virement(mots: list[str], montant: int, virements: list[VirementAttendu]) -> Classement | None:
    egaux = [v for v in virements if v.remaining_cents == montant]
    if len(egaux) == 1:
        return Classement("transfer", egaux[0].seat_id)
    if len(egaux) < 2:
        return None
    nommes = [v for v in egaux if _contient(mots, normalise(v.seat_name).split())]
    if len(nommes) == 1:
        return Classement("transfer", nommes[0].seat_id)
    return Classement("to_tell", question="whose_transfer")


def _est_un_virement(mots: list[str]) -> bool:
    return not MOTS_DE_VIREMENT.isdisjoint(mots)


def _par_le_dictionnaire(mots: list[str], charges: list[ChargeDuFoyer]) -> Classement | None:
    if _est_un_virement(mots):
        return None
    postes = {c.code: c.id for c in sorted(charges, key=lambda c: str(c.id)) if c.nature == "post" and c.code}
    # Le poste à l'enseigne la plus précise (le plus de mots) ; deux postes à égalité : on ne devine pas.
    trouves = {
        code: max(len(e.split()) for e in COMMERCANTS[code] if _contient(mots, e.split()))
        for code in postes
        if code in COMMERCANTS and any(_contient(mots, e.split()) for e in COMMERCANTS[code])
    }
    meilleurs = [code for code, n in trouves.items() if n == max(trouves.values())]
    return Classement("post", postes[meilleurs[0]], estimated=True) if len(meilleurs) == 1 else None


def classe_le_perso(
    operation: Operation,
    regles: list[Regle],
    charges: list[ChargeDuFoyer],
    regles_du_foyer: list[Regle],
    charges_du_foyer: list[ChargeDuFoyer],
) -> Classement:
    """Propose l'étiquette d'une opération perso d'après les règles et les charges de son titulaire.

    Celles du foyer ne sont lues que pour poser la question « C'était pour le foyer ? », jamais pour ranger.
    """
    propre = classe(operation, regles, charges, [])
    if propre != A_TOI_DE_DIRE or operation.amount_cents >= 0:
        return propre
    vers_une_charge = [r for r in regles_du_foyer if r.target_kind in {"post", "fixed"}]
    if classe(operation, vers_une_charge, charges_du_foyer, []).kind in {"post", "fixed"}:
        return POUR_LE_FOYER
    mots = normalise(operation.label).split()
    if _est_un_virement(mots):
        return A_TOI_DE_DIRE
    if any(_contient(mots, e.split()) for enseignes in COMMERCANTS.values() for e in enseignes):
        return Classement("unplanned", estimated=True)
    return A_TOI_DE_DIRE
