"""Le dictionnaire public de commerçants par poste (D10) : des enseignes connues de tous.

Une entrée est une suite de mots normalisés (`classement.normalise`) : « mc donald » reconnaît
« MC DONALD'S PARIS 0423 ». Le dictionnaire ne sait que ranger un débit sur le poste du foyer qui porte la
pastille ; un foyer sans ce poste n'a pas de réponse. Aucune donnée d'un foyer, aucun nom de personne :
c'est un référentiel, comme le catalogue.
"""

from typing import Final

# pastille du poste -> les enseignes (une suite de mots normalisés chacune)
COMMERCANTS: Final[dict[str, tuple[str, ...]]] = {
    "groceries": (
        "carrefour",
        "leclerc",
        "auchan",
        "lidl",
        "aldi",
        "intermarche",
        "monoprix",
        "franprix",
        "picard",
        "biocoop",
        "grand frais",
        "super u",
        "systeme u",
        "cora",
        "netto",
    ),
    "fuel": ("total access", "esso", "shell", "station service"),
    "tolls_parking": ("vinci autoroutes", "sanef", "aprr", "peage", "parking", "indigo"),
    "restaurants": ("restaurant", "brasserie", "pizzeria", "trattoria", "bistrot"),
    "fast_food": ("mcdonald", "mc donald", "burger king", "kfc", "subway", "five guys", "o tacos"),
    "bakery_coffee": ("boulangerie", "patisserie", "starbucks", "brioche doree"),
    "pharmacy": ("pharmacie", "parapharmacie"),
    "doctor": ("docteur", "cabinet medical", "kine", "dentiste", "laboratoire"),
    "hairdresser_beauty": ("coiffeur", "coiffure", "sephora", "institut de beaute"),
    "shopping": ("amazon", "fnac", "zara", "decathlon", "kiabi", "cdiscount"),
    "outings": ("cinema", "ugc", "pathe", "gaumont", "theatre", "concert", "billetterie"),
    "vet": ("veterinaire",),
    "pet_food": ("animalerie", "zooplus", "truffaut"),
}
