"""Le référentiel du Budget : les sept thèmes, leurs pastilles (charges habituelles) et les oublis fréquents.

Les libellés sont des données, rendues telles quelles par `GET /budget/catalog`. Un `code` est la clé d'une
pastille : `budget_pose_une_charge` le garde dans `natural_key` si le foyer n'en a qu'une.
"""

from dataclasses import dataclass
from typing import Literal

Periode = Literal["month", "quarter", "year"]
Nature = Literal["fixed", "post"]


@dataclass(frozen=True)
class Pastille:
    code: str
    label: str
    period: Periode = "month"
    nature: Nature = "fixed"
    # Quand la pastille demande « loyer, ou crédit ? » : le code de la charge si c'est un crédit.
    credit_code: str | None = None


@dataclass(frozen=True)
class Theme:
    number: int
    label: str
    # Ce que le thème montre ; le crédit auto figure dans deux thèmes.
    pastilles: tuple[Pastille, ...]


@dataclass(frozen=True)
class Oubli:
    """Une charge qu'on oublie souvent de dire, rappelée à la fin ; les annuelles passent en tête."""

    code: str
    label: str
    theme: int
    period: Periode
    nature: Nature = "fixed"
    annual_first: bool = False


def _p(code: str, label: str, period: Periode = "month", nature: Nature = "fixed") -> Pastille:
    return Pastille(code, label, period, nature)


LOYER_OU_CREDIT = Pastille("rent", "Loyer ou crédit", credit_code="home_loan")
CREDIT_DU_LOGEMENT = _p("home_loan", "Crédit du logement")
CREDIT_AUTO = _p("car_loan", "Crédit auto")

THEMES: tuple[Theme, ...] = (
    Theme(
        1,
        "Logement",
        (
            LOYER_OU_CREDIT,
            _p("electricity", "Électricité"),
            _p("gas", "Gaz"),
            _p("water", "Eau", "quarter"),
            _p("internet", "Internet"),
            _p("home_insurance", "Assurance habitation"),
            _p("condo", "Copropriété", "quarter"),
            _p("property_tax", "Taxe foncière", "year"),
        ),
    ),
    Theme(
        2,
        "Crédits",
        (
            CREDIT_DU_LOGEMENT,
            CREDIT_AUTO,
            _p("student_loan", "Prêt étudiant"),
            _p("personal_loan", "Prêt personnel"),
            _p("consumer_credit", "Crédit conso"),
            _p("credit_insurance", "Assurance des crédits"),
        ),
    ),
    Theme(
        3,
        "Voiture et transports",
        (
            CREDIT_AUTO,
            _p("car_insurance", "Assurance auto"),
            _p("fuel", "Essence", nature="post"),
            _p("car_maintenance", "Entretien", "year"),
            _p("tolls_parking", "Péages, parking", nature="post"),
            _p("public_transport", "Transports en commun"),
        ),
    ),
    Theme(
        4,
        "Manger",
        (
            _p("groceries", "Courses", nature="post"),
            _p("restaurants", "Restaurants", nature="post"),
            _p("fast_food", "Fast-food à emporter", nature="post"),
            _p("work_lunch", "Déjeuners au travail", nature="post"),
            _p("canteen", "Cantine", nature="post"),
            _p("bakery_coffee", "Boulangerie, café", nature="post"),
        ),
    ),
    Theme(
        5,
        "Abonnements",
        (
            _p("mobile_plan", "Forfait mobile"),
            _p("gym", "Salle de sport"),
            _p("streaming", "Vidéo à la demande"),
            _p("music", "Musique"),
            _p("cloud_storage", "Stockage en ligne"),
            _p("press", "Presse"),
        ),
    ),
    Theme(
        6,
        "Santé et loisirs",
        (
            _p("health_insurance", "Mutuelle"),
            _p("doctor", "Médecin", nature="post"),
            _p("pharmacy", "Pharmacie", nature="post"),
            _p("hairdresser_beauty", "Coiffeur, beauté", nature="post"),
            _p("shopping", "Shopping", nature="post"),
            _p("outings", "Sorties et culture", nature="post"),
            _p("holidays", "Vacances", "year", "post"),
        ),
    ),
    Theme(
        7,
        "Enfants et animaux",
        (
            _p("childcare", "Garde"),
            _p("school", "École, cantine"),
            _p("activities", "Activités"),
            _p("boarding", "Pension"),
            _p("vet", "Vétérinaire", nature="post"),
            _p("pet_food", "Croquettes", nature="post"),
        ),
    ),
)

OUBLIS: tuple[Oubli, ...] = (
    Oubli("property_tax", "Taxe foncière", 1, "year", annual_first=True),
    Oubli("car_maintenance", "Entretien de la voiture", 3, "year", annual_first=True),
    Oubli("income_tax", "Impôts", 1, "year", annual_first=True),
    Oubli("holidays", "Vacances", 6, "year", "post", annual_first=True),
    Oubli("gifts", "Cadeaux", 6, "year", "post", annual_first=True),
    Oubli("water", "Eau", 1, "quarter"),
)


CODES_DES_OUBLIS: frozenset[str] = frozenset(oubli.code for oubli in OUBLIS)

# Les codes qu'une charge peut porter : une pastille ou un oubli fréquent.
CODES: frozenset[str] = (
    frozenset(pastille.code for theme in THEMES for pastille in theme.pastilles) | CODES_DES_OUBLIS
)


def pastille(code: str) -> Pastille | None:
    return next((p for theme in THEMES for p in theme.pastilles if p.code == code), None)


def themes_de(code: str) -> tuple[int, ...]:
    """Les thèmes où une pastille s'affiche : un seul, sauf le crédit auto (Crédits et Voiture)."""
    return tuple(theme.number for theme in THEMES if any(p.code == code for p in theme.pastilles))


def oublis_a_rappeler(codes_deja_poses: frozenset[str]) -> tuple[Oubli, ...]:
    """Les oublis fréquents moins les charges déjà posées dans le foyer, les annuelles en tête."""
    restants = tuple(oubli for oubli in OUBLIS if oubli.code not in codes_deja_poses)
    return tuple(sorted(restants, key=lambda oubli: not oubli.annual_first))
