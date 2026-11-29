"""L'oracle des règles de calcul du Budget (spec « Le monde Budget », § 4, § 5.4, § 10).

Écrit à partir de la spec, sans SQL et sans copier les formules des fonctions `public.budget_*` : des
`Fraction` et des boucles là où la base fait de l'arithmétique entière. Il ne sert qu'aux tests : les règles
vivent dans la base et ne sont jamais recopiées en Python ailleurs.

Tout est en centimes (entiers). Une entrée hors domaine lève `ErreurDeCalcul` avec le `sqlstate` que la base
rend pour la même entrée.
"""

import calendar
import math
from datetime import date
from fractions import Fraction

BORNE_CENTIMES = 10_000_000_000
BORNE_TOTAL_A_REPARTIR = 100_000_000
BORNE_POIDS = 100_000_000
EURO = 100
SEUIL_DU_RESTE = 100
MOIS_PAR_PERIODE = {"month": 1, "quarter": 3, "year": 12}


class ErreurDeCalcul(ValueError):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def _centimes(*valeurs: int) -> None:
    if any(abs(valeur) > BORNE_CENTIMES for valeur in valeurs):
        raise ErreurDeCalcul("23514")


def _periode(periode: str) -> int:
    if periode not in MOIS_PAR_PERIODE:
        raise ErreurDeCalcul("23514")
    return MOIS_PAR_PERIODE[periode]


def _mois(*mois: int) -> None:
    if any(not 1 <= m <= 12 for m in mois):
        raise ErreurDeCalcul("22023")


def _euro_inferieur(centimes: int) -> int:
    return math.floor(Fraction(centimes, EURO)) * EURO


def _euro_superieur(centimes: int) -> int:
    return math.ceil(Fraction(centimes, EURO)) * EURO


def parts(total: int, poids: list[int], sens: str) -> list[int]:
    """Chaque part du total selon son poids, arrondie à l'euro : `haut` (supérieur) ou `bas` (inférieur)."""
    _centimes(total)
    if not 0 <= total <= BORNE_TOTAL_A_REPARTIR:
        raise ErreurDeCalcul("22003")
    if sens not in ("haut", "bas") or not 1 <= len(poids) <= 2:
        raise ErreurDeCalcul("22023")
    if any(not 0 <= poids_i <= BORNE_POIDS for poids_i in poids) or sum(poids) <= 0:
        raise ErreurDeCalcul("22023")
    arrondi = _euro_superieur if sens == "haut" else _euro_inferieur
    return [arrondi(Fraction(total * poids_i, sum(poids))) for poids_i in poids]


def mensualise(montant: int, periode: str) -> int:
    """Le montant par mois d'une charge, au centime supérieur."""
    _centimes(montant)
    nombre_de_mois = _periode(periode)
    if montant < 0:
        raise ErreurDeCalcul("22023")
    return math.ceil(Fraction(montant, nombre_de_mois))


def _mois_depuis_la_derniere_echeance(periode: str, mois_d_echeance: int, mois: int) -> int:
    """Combien de mois depuis la dernière échéance, ce mois compris (0 le mois d'une échéance)."""
    pas = MOIS_PAR_PERIODE[periode]
    echeances = {(mois_d_echeance - 1 + pas * k) % 12 + 1 for k in range(12)}
    ecoules = 0
    courant = mois
    while courant not in echeances:
        courant = 12 if courant == 1 else courant - 1
        ecoules += 1
    return ecoules


def garde(montant: int, periode: str, mois_d_echeance: int, mois: int) -> int:
    """Ce qui est gardé ce mois-ci pour une charge non mensuelle ; 0 pour une charge mensuelle."""
    _centimes(montant)
    _periode(periode)
    if periode == "month":
        return 0
    _mois(mois_d_echeance, mois)
    ecoules = _mois_depuis_la_derniere_echeance(periode, mois_d_echeance, mois)
    if ecoules == 0:
        return montant
    return min(montant, mensualise(montant, periode) * ecoules)


def reserve(montant: int, periode: str, mois_d_echeance: int, mois: int, passee: bool) -> int:
    """La réserve d'une charge fixe : une seule, jamais deux."""
    _centimes(montant)
    _periode(periode)
    if passee:
        return 0
    if periode == "month":
        return montant
    return garde(montant, periode, mois_d_echeance, mois)


def _numero_de_mois(jour: date) -> int:
    return jour.year * 12 + jour.month - 1


def manque_d_echeance(montant: int, periode: str, premier_mois: date, mois_d_echeance: date) -> int:
    """Ce qui manquera à l'échéance d'une charge posée en cours de cycle."""
    _centimes(montant)
    nombre_de_mois = _periode(periode)
    if periode == "month":
        return 0
    collectes = _numero_de_mois(mois_d_echeance) - _numero_de_mois(premier_mois) + 1
    collectes = min(nombre_de_mois, max(0, collectes))
    return montant - min(montant, mensualise(montant, periode) * collectes)


def surplus_d_arrondi(parts_versees: list[int], total: int) -> int:
    _centimes(total)
    return sum(parts_versees) - total


def finir_le_mois(
    solde: int, en_attente: int, reserve_totale: int, coussin: int, mis_de_cote: int, jours_restants: int
) -> tuple[int, int | None]:
    """« Pour finir le mois » et « par jour », tous deux à l'euro inférieur ; pas de « par jour » sous 0."""
    _centimes(solde, en_attente, reserve_totale, coussin, mis_de_cote)
    montant = _euro_inferieur(solde - en_attente - reserve_totale - coussin - mis_de_cote)
    if montant < 0 or jours_restants < 1:
        return montant, None
    return montant, _euro_inferieur(Fraction(montant, jours_restants))


def solde_sans_banque(annonces: int, report_garde: int, report_coussin: int, depenses_notees: int) -> int:
    _centimes(annonces, report_garde, report_coussin, depenses_notees)
    return annonces + report_garde + report_coussin - depenses_notees


def compte_au_point(montant: int, periode: str, debit: int) -> int:
    """Au point du mois, une charge qui ne tombe pas chaque mois compte pour sa mensualité."""
    _centimes(montant, debit)
    _periode(periode)
    return debit if periode == "month" else mensualise(montant, periode)


def jours_restants(jour: date) -> int:
    """Les jours qui restent dans le mois, aujourd'hui compris."""
    return calendar.monthrange(jour.year, jour.month)[1] - jour.day + 1


def virement(part: int, ajustement: int, manque: int, avances: int, report: int) -> tuple[int, int]:
    """(le virement du mois, le report vers le mois suivant)."""
    _centimes(part, ajustement, manque, avances, report)
    solde = part + ajustement + manque - avances - report
    return max(0, solde), max(0, -solde)


def point(prevu: int, depense: int) -> tuple[int, int]:
    """(le reste à l'euro inférieur, le manque à l'euro supérieur) ; l'un des deux seulement n'est pas nul."""
    _centimes(prevu, depense)
    ecart = prevu - depense
    return _euro_inferieur(max(0, ecart)), _euro_superieur(max(0, -ecart))


def effort(part: int, revenu: int) -> int | None:
    """La part du revenu qu'une part représente, en pourcentage entier, la moitié vers le haut."""
    _centimes(part, revenu)
    if revenu <= 0 or part < 0:
        return None
    return min(100_000, math.floor(Fraction(part * 100, revenu) + Fraction(1, 2)))


def jour_de_preparation(mois: date) -> date:
    """Le 29 du mois, ou son dernier jour s'il n'a pas de 29."""
    return date(mois.year, mois.month, min(29, calendar.monthrange(mois.year, mois.month)[1]))


def parts_du_reste(reste: int, poids: list[int], sens: str) -> tuple[list[int], int]:
    """(les parts, l'écart au coussin : ce que l'arrondi ne distribue pas)."""
    repartition = parts(reste, poids, sens)
    return repartition, reste - sum(repartition)


def a_une_question(repartition: list[int]) -> bool:
    """Le reste mérite une question aux deux si l'un des deux en reçoit au moins un euro."""
    return any(part >= SEUIL_DU_RESTE for part in repartition)
