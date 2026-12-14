"""Les soixante phrases du jeu `dictee` (plan des évaluations, § 2 et I15d), écrites par nous : ce qu'une
personne dit à Popote en cuisine. Chacune porte les aliments et les quantités que la dictée doit rendre.

Le texte est écrit comme il se dit, nombres en lettres : la synthèse le prononce tel quel, et la normalisation
de l'évaluation (`popote_api.ia.evals.audio`) ramène « deux cent cinquante grammes » et « 250 g » à une
seule forme. Une quantité qui s'écrit de plusieurs façons sans forme commune (« un kilo et demi » ou
« 1,5 kg ») reste dans la phrase mais n'est pas attendue : la dictée serait jugée sur une écriture, pas sur ce
qu'elle entend.
"""

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class Element:
    food: str
    quantity: str | None = None


@dataclass(frozen=True)
class Phrase:
    id: str
    text: str
    elements: tuple[Element, ...]


def _phrase(number: int, text: str, *elements: tuple[str, str | None]) -> Phrase:
    return Phrase(f"p{number:02d}", text, tuple(Element(food, quantity) for food, quantity in elements))


PHRASES: Final = (
    # Quantités et nombres dits.
    _phrase(1, "deux cent cinquante grammes de farine.", ("farine", "250 g")),
    _phrase(2, "une demi baguette et un quart de beurre.", ("baguette", "une demi"), ("beurre", "un quart")),
    _phrase(3, "cent vingt-cinq grammes de lardons pour la quiche.", ("lardons", "125 g")),
    _phrase(4, "trois cents grammes de pâtes et deux tomates.", ("pâtes", "300 g"), ("tomates", "2")),
    _phrase(5, "soixante-quinze centilitres de lait demi-écrémé.", ("lait", "75 cl")),
    _phrase(6, "un kilo de pommes de terre pour la purée.", ("pommes de terre", "un kilo")),
    _phrase(7, "quatre-vingt-dix grammes de chocolat noir.", ("chocolat", "90 g")),
    _phrase(8, "un demi-litre de crème liquide.", ("crème", "un demi-litre")),
    _phrase(9, "six œufs et deux cents grammes de sucre.", ("œufs", "6"), ("sucre", "200 g")),
    _phrase(10, "mille deux cents grammes de poulet en morceaux.", ("poulet", "1200 g")),
    _phrase(11, "un quart de pastèque au goûter.", ("pastèque", "un quart")),
    _phrase(12, "trois yaourts nature et une demi mangue.", ("yaourts", "3"), ("mangue", "une demi")),
    _phrase(13, "quarante grammes de parmesan râpé.", ("parmesan", "40 g")),
    _phrase(14, "un litre de bouillon de légumes.", ("bouillon", "un litre")),
    _phrase(15, "cinq cents grammes de bœuf haché.", ("bœuf haché", "500 g")),
    _phrase(16, "deux cuillères à soupe d'huile d'olive.", ("huile d'olive", "2")),
    _phrase(17, "un kilo et demi de carottes.", ("carottes", None)),
    _phrase(18, "cent cinquante grammes de riz basmati.", ("riz", "150 g")),
    _phrase(19, "huit tranches de jambon blanc.", ("jambon", "8")),
    _phrase(20, "un tiers de la tarte aux pommes.", ("tarte aux pommes", "un tiers")),
    # Jours et repas.
    _phrase(
        21, "lundi soir on a mangé des lentilles et une saucisse.", ("lentilles", None), ("saucisse", None)
    ),
    _phrase(22, "mardi midi, une salade de pois chiches.", ("pois chiches", None)),
    _phrase(23, "mercredi j'ai pris deux crêpes au sucre.", ("crêpes", "2")),
    _phrase(24, "jeudi, cent grammes de saumon fumé et du pain.", ("saumon", "100 g"), ("pain", None)),
    _phrase(25, "vendredi soir, pizza aux quatre fromages.", ("pizza", None)),
    _phrase(26, "samedi matin, un bol de muesli avec du lait.", ("muesli", None), ("lait", None)),
    _phrase(27, "dimanche midi, le gigot avec des flageolets.", ("gigot", None), ("flageolets", None)),
    _phrase(28, "ce matin, deux tartines de beurre et un café.", ("tartines", "2"), ("café", None)),
    _phrase(29, "hier soir une soupe de potiron.", ("soupe de potiron", None)),
    _phrase(30, "au petit déjeuner, une banane et un yaourt.", ("banane", None), ("yaourt", None)),
    # Noms de plats.
    _phrase(31, "ce soir c'est hachis parmentier.", ("hachis parmentier", None)),
    _phrase(32, "une part de blanquette de veau.", ("blanquette de veau", None)),
    _phrase(33, "deux assiettes de ratatouille.", ("ratatouille", "2")),
    _phrase(34, "un gratin dauphinois pour quatre.", ("gratin dauphinois", None)),
    _phrase(35, "un bol de soupe à l'oignon.", ("soupe à l'oignon", None)),
    _phrase(36, "des endives au jambon, trois chacun.", ("endives au jambon", "3")),
    _phrase(37, "un croque-monsieur et une salade verte.", ("croque-monsieur", None), ("salade", None)),
    _phrase(38, "le reste du bœuf bourguignon.", ("bœuf bourguignon", None)),
    _phrase(39, "une tartiflette, une grosse part.", ("tartiflette", None)),
    _phrase(40, "deux parts de quiche lorraine.", ("quiche lorraine", "2")),
    # Reprises et fautes à l'oral.
    _phrase(41, "des pâtes, non pardon, du riz avec du thon.", ("riz", None), ("thon", None)),
    _phrase(42, "trois, enfin quatre clémentines.", ("clémentines", "4")),
    _phrase(43, "on a mangé genre deux cents grammes de frites.", ("frites", "200 g")),
    _phrase(44, "ben j'ai pris un steak haché, voilà.", ("steak haché", None)),
    _phrase(45, "chais pas, à peu près cent grammes de fromage.", ("fromage", "100 g")),
    _phrase(46, "les courgettes, les deux qui restaient.", ("courgettes", "2")),
    _phrase(47, "un paquet de chips, le petit paquet.", ("chips", None)),
    _phrase(48, "du poisson pané, trois morceaux je crois.", ("poisson pané", "3")),
    _phrase(49, "ajoute des poireaux, deux poireaux.", ("poireaux", "2")),
    _phrase(50, "un compote, une compote de pommes.", ("compote de pommes", None)),
    # Hésitations.
    _phrase(51, "euh, deux cent cinquante grammes de champignons.", ("champignons", "250 g")),
    _phrase(52, "alors euh, un avocat et euh des crevettes.", ("avocat", None), ("crevettes", None)),
    _phrase(53, "euh trois carrés de chocolat.", ("chocolat", "3")),
    _phrase(54, "un, euh, un demi-litre de jus d'orange.", ("jus d'orange", "un demi-litre")),
    _phrase(55, "hum, des haricots verts, cent cinquante grammes.", ("haricots verts", "150 g")),
    _phrase(56, "euh, une omelette avec deux œufs.", ("omelette", None), ("œufs", "2")),
    _phrase(57, "deux, euh, deux kiwis.", ("kiwis", "2")),
    _phrase(58, "euh le taboulé, une petite assiette.", ("taboulé", None)),
    _phrase(59, "heu, soixante grammes de noix.", ("noix", "60 g")),
    _phrase(
        60, "un, euh, un croissant et un pain au chocolat.", ("croissant", None), ("pain au chocolat", None)
    ),
)

# Ce que la route de dictée envoie comme vocabulaire du foyer : les aliments qu'il note le plus (au plus cent,
# `popote_api.ia.vocabulaire`). Ceux des phrases, et d'autres qu'aucune phrase ne dit.
VOCABULARY: Final = tuple(
    sorted(
        {element.food for phrase in PHRASES for element in phrase.elements}
        | {"skyr", "tempeh", "quinoa", "boulgour", "épinards", "brocoli", "aubergine", "fenouil", "comté"}
    )
)
