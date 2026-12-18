"""Reconnaître l'aliment CIQUAL d'un nom d'ingrédient (plan R8a) : pur, port de `worker/src/aliment.ts`.

Une recette écrit « farine », CIQUAL écrit « Farine de blé tendre ou froment T55 (pour pains) » : il n'y a pas
de correspondance exacte, seulement une meilleure, et il faut savoir dire « je ne sais pas » plutôt que de
rattacher au hasard, sinon les valeurs sont fausses sans prévenir. Les scores et les choix sont ceux de
l'original, aliment pour aliment (`tests/fixtures/generees/reconnaissance.json`).
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from typing import Final
from uuid import UUID

from popote_api.domain.recipes.ingredient_line import WrittenForm
from popote_api.domain.recipes.quantity import SURE_CONFIDENCE

THRESHOLD: Final = Decimal("0.34")  # sous ce score, on ne rattache pas ; réglé sur le corpus
MAX_CANDIDATES: Final = 3
_CONFIDENCE_STEP: Final = Decimal("0.001")
# À score égal, le vainqueur ne dépend pas de l'ordre de lecture de la base : le nom le plus court (le plus
# générique), puis l'alphabet. Sinon la même page lue deux fois donnait deux aliments.
_TIE_DIGITS: Final = 9

# NFD ne décompose pas les ligatures : « Œuf » restait « uf », l'ingrédient le plus courant ne trouvait rien.
_LIGATURES: Final = str.maketrans({"œ": "oe", "Œ": "oe", "æ": "ae", "Æ": "ae", "ß": "ss"})
_NOT_FOLDED: Final = re.compile("[^a-z0-9 ]")
_SPACES: Final = re.compile(" +")

# Ne discriminent rien. Compter ce qu'une recette écrit pour dire « pas beaucoup » faisait perdre le sel
# d'« un peu de sel » contre un beurre demi-sel.
_STOP_WORDS: Final = frozenset(
    {
        "de", "du", "des", "la", "le", "les", "un", "une", "a", "au", "aux", "en", "et", "ou", "pour",
        "avec", "sans", "bio", "frais", "fraiche", "nature", "environ", "peu", "quelques", "quelque",
        "petit", "petite", "gros", "grosse", "grand",
        # Au pluriel aussi : « petits oignons » rendait les petits pois, dont « petits » était la tête.
        "petits", "petites", "grosses", "grande", "grands", "grandes",
        # HelloFresh redit le nombre en lettres, « 2 pièce(s) Deux oignons » : « deux » ne nomme rien.
        "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "dix", "douze",
    }
)  # fmt: skip
# « Viande de bœuf » est du bœuf : « viande » en tête choisissait « Viande des Grisons ».
_MEAT_OF: Final = re.compile(r"^viandes? d(?:e|u)? (?=\S)")
# Le poulet jaune est une race que CIQUAL ne nomme pas, pas une couleur : « jaune » cachait le poulet de son
# synonyme, et « 2 filets de poulet jaune » rendait le pilon, sûr.
_YELLOW_CHICKEN: Final = re.compile(r"\b(poulets?) jaunes?\b")
# Le mot nié ne nomme pas l'aliment : chercher « salé » dans « beurre non salé » choisissait le beurre salé.
_NEGATED_WORD: Final = re.compile(r"\bnon \S+")
# Les coquilles que les sites publient : « 1 gros formage de chèvre frais » rendait du lait de chèvre, « 50 gr
# de farne » rien.
_TYPOS: Final[Mapping[str, str]] = {"formage": "fromage", "farne": "farine"}
_ARTICLES: Final = frozenset({"de", "du", "des", "la", "le", "les", "un", "une", "au", "aux", "en", "et"})

# Les préparations industrielles, pénalisées quand la recette ne les demande pas : « poulet » tombait sur
# « Poulet au curry, préemballé ».
_PENALTIES: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"pr[ée]emball", r"appertis", r"surgel", r"d[ée]shydrat", r"reconstitu", r"enrichi",
        r"pour nourrisson", r"all[ée]g[ée]", r"sp[ée]cialit",
    )
)  # fmt: skip
# L'aliment transformé, pénalisé fort : « tomate » rendait « Tomate, séchée », cinq fois les calories de la
# fraîche. Franchissable : « tomates séchées » retrouve le mot.
_TRANSFORMATIONS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"s[ée]ch[ée]", r"en poudre", r"fum[ée]", r"pur[ée]e", r"germ[ée]", r"confit", r"marin[ée]",
        r"pan[ée]", r"farci", r"au sirop", r"en conserve", r"lyophilis", r"concentr[ée]", r"r[ée]hydrat",
        r"pr[ée]par[ée]", r"assaisonn", r"en croûte", r"sauc[ée]", r"aromatis", r"sucr[ée]", r"confiture",
    )
)  # fmt: skip
# « Sans » et « non » nient le mot qui les suit, et lui seul : « Thé vert, infusé, non sucré » n'est pas
# sucré, mais « non affinée à tartiner (…) aromatisée » reste aromatisée. 67 noms du référentiel perdaient
# ainsi une pénalité qui ne les visait pas, dont « Salade verte, crue, sans assaisonnement ».
_NEGATED: Final = re.compile(r"(?<![^\s,(])(?:sans|non)\s+[^\s,()]+", re.IGNORECASE)
_PENALTY_FACTOR: Final = 0.6
_TRANSFORMATION_FACTOR: Final = 0.45
# « Tomate, crue » ne parle que de tomate : ces mots ne comptent pas comme des mots en trop.
_BASE_STATE: Final = frozenset({"cru", "crue", "entier", "entiere", "demi", "standard"})
# Chiffres, taux et unités : une spécification (« Beurre à 82% MG, doux »), jamais un autre aliment.
_SPECIFICATION: Final = re.compile(r"[0-9]+|mg|g|kg|ml|cl|l|uht|t[0-9]+|[a-z][0-9]+")
# « Sel au céleri » n'est pas du sel. Vu sur la tête seule : un « ou » ouvre une alternative, pas un mélange.
_COMPOSITE: Final = re.compile(r"\b(?:au|aux|a la|a l|fourre|fourree|sauce)\b")
_COMPOSITE_FACTOR: Final = (
    0.7  # à 0,5, « mozzarella », dont le composite est la seule entrée, n'avait plus rien
)
# `re.ASCII` : l'original découpe sur le nom non plié avec le `\b` de JavaScript, qui ne voit pas les accents.
_HEAD_END: Final = re.compile(r"[,(]|\bou\b", re.ASCII)
_GENERIC: Final = re.compile("aliment moyen", re.IGNORECASE)
_GENERIC_FACTOR: Final = 1.08
_COOKED: Final = "cuit"
_COOKED_FACTOR: Final = 0.75  # une recette qui ne précise rien pèse l'aliment cru
# L'état que l'aliment porte dans son nom, plié : « Pois chiche, sec », « Thon, au naturel, appertisé ».
_DRIED: Final = re.compile(r"\b(?:secs?|seches?|sechee?s?|deshydrate\w*|lyophilise\w*)\b")
_NAMED_RAW: Final = re.compile(r"\bcrue?s?\b")
_CANNED: Final = re.compile(r"\bappertise")
_CONCENTRATED: Final = re.compile(r"\bconcentre")
_PLANT_BASED: Final = re.compile(r"\bvegeta")
# Un aliment qui n'a pas la forme écrite est un autre aliment : assez bas pour que le plus haut score possible
# (générique et premier mot : 1,458) reste à confirmer, et qu'un aliment de la bonne forme passe devant.
_CONTRADICTED_FACTOR: Final = 0.5
# Ce que la forme écrite demande, ajouté à la demande pour lever les pénalités qui le visent : des tomates
# en conserve sont appertisées, de la levure sèche est déshydratée, une tomate concentrée est en boîte.
_DEMANDED_BY_FORM: Final[Mapping[WrittenForm, str]] = {
    WrittenForm.CANNED: "appertise en conserve",
    WrittenForm.DRAINED: "appertise en conserve",
    WrittenForm.DRIED: "seche deshydrate lyophilise",
    WrittenForm.CONCENTRATED: "concentre appertise",
}
# Une couleur, une forme, un morceau : ils précisent un aliment, ils ne le nomment jamais seuls. « Haricots
# noirs » rendait « Lieu noir », « poudre de chili » une poudre cacaotée pour bébé, « colorant alimentaire »
# une levure alimentaire, « coeur de céleri » un coeur de porc.
_QUALIFIERS: Final = frozenset(
    {
        "noir", "noire", "blanc", "blanche", "rouge", "vert", "verte", "jaune", "poudre", "filet",
        "preparation", "alimentaire", "coeur",
    }
)  # fmt: skip
# « carotte » choisissait « Bœuf aux carottes » : le premier mot du nom est la chose, pas un complément.
_LEADING_WORD_FACTOR: Final = 1.35
_TAIL_WORD_BONUS: Final = 0.12  # « lait demi-écrémé » contre « Lait demi-écrémé, UHT »
# Un mot écrit que l'aliment ne porte pas laisse un doute, quel que soit le score : « piment d'Espelette »
# rendait « Piment, cru », « purée de pommes de terre » une compote de pommes, sûrs. Un aliment qui porte tous
# les mots passe devant, un autre reste à confirmer. Ne comptent pas les mots qui ne nomment pas l'aliment :
# un qualificatif (une couleur se juge à part), l'état de base, une spécification, l'état écrit
# (`_contradicts`) ; ni ceux d'un synonyme, qui est une décision.
_UNSURE_CEILING: Final = float(SURE_CONFIDENCE - _CONFIDENCE_STEP)
_WRITTEN_FORM_WORD: Final = re.compile(
    r"(?:pre)?cuite?|bouillie?|crue?|sec|seche|sechee?|deshydrate\w*|lyophilise\w*|concentre\w*|conserve"
    r"|boite|appertise\w*|egoutte\w*|vegeta\w*"
)
_SURE: Final = SURE_CONFIDENCE.quantize(_CONFIDENCE_STEP)
# Ce qui dit comment la recette choisit ou compte l'aliment, jamais lequel (mesure du 17/12 sur 37 recettes du
# catalogue : « tête d'ail », « belle aubergine », « persil plat », « miel d'acacia », « cacao amer » ; du
# 18/12 : « carottes nantaises », « oignons botte », « pommes de terre à chair jaune », « feuilles de
# thym ») : un premier sans rival qui ne les porte pas est sûr (`_unrivalled`). Pliés, sans pluriel.
_DESCRIPTIONS: Final = frozenset(
    {
        "gousse", "tete", "belle", "beau", "plat", "liquide", "acacia", "amer", "amere", "nantaise", "botte",
        "chair", "feuille",
    }
)  # fmt: skip
# Une autre couleur que celle écrite est un autre aliment : « vinaigre de vin blanc » rendait le vin rouge.
_COLOURS: Final[Mapping[str, str]] = {
    "blanc": "blanc", "blanche": "blanc", "rouge": "rouge", "vert": "vert", "verte": "vert",
    "jaune": "jaune", "noir": "noir", "noire": "noir",
}  # fmt: skip

# Les noms usuels que CIQUAL nomme autrement : courte, écrite à la main, étendue d'après la mesure. Elle
# précède le rattachement sans le remplacer ; chaque ligne est une décision qu'on peut relire.
SYNONYMS: Final[Mapping[str, str]] = {
    "maizena": "amidon de mais",
    "fecule de mais": "amidon de mais",
    "cassonade": "sucre roux",
    "vergeoise": "sucre roux",
    # CIQUAL nomme la butternut « Courge doubeurre » : « courge butternut » rendait la courge générique.
    "butternut": "courge doubeurre butternut",
    "courge butternut": "courge doubeurre butternut",
    # CIQUAL nomme le potimarron par son autre nom : « courge potimarron » rendait la courge générique.
    "potimarron": "courge hokkaido",
    # Au Québec, l'échalote française est l'échalote ; « échalote » seule y désigne l'oignon vert.
    "echalote francaise": "echalote",
    "pomme de terre": "pomme de terre chair ferme",
    # Mesure du 14/12/2026 sur une base neuve (#1074) : une cible qui répète les qualificatifs de CIQUAL
    # rattache le bon aliment sans en être sûre (« poulet filet sans peau cru » : 0,734), et la ligne restait
    # à confirmer quoi qu'on écrive. Une clé écrite sans mots vides, « cuisse poulet », vaut aussi pour
    # « cuisses de poulet ». Le bouillon d'une recette est le liquide, jamais la poudre.
    "poulet": "poulet filet",
    "blanc poulet": "poulet filet",
    "filet poulet": "poulet filet",
    "escalope poulet": "poulet filet",
    "cuisse poulet": "poulet cuisse peau",
    "pilon poulet": "poulet pilon",
    "escalope dinde": "dinde escalope",
    "escalope veau": "veau escalope",
    "magret": "canard magret",
    "magret canard": "canard magret",
    "steak hache": "boeuf hache 15",
    "viande hachee": "boeuf hache 15",
    "boeuf hache": "boeuf hache 15",
    "boeuf hachee": "boeuf hache 15",
    "lardon": "lardon fume cru",
    "creme fraiche": "creme de lait 30 mg epaisse rayon frais",
    "creme epaisse": "creme de lait 30 mg epaisse rayon frais",
    "creme legere": "creme de lait 15 a 20 mg legere fluide",
    "bouillon volaille": "bouillon de volaille deshydrate reconstitue",
    "bouillon boeuf": "bouillon de boeuf deshydrate reconstitue",
    "bouillon legume": "bouillon de legumes deshydrate reconstitue",
    # Mesure du 18/09/2026 sur trente ingrédients courants : « beurre » rendait « Haricot beurre », « pâtes »
    # « Pâté breton », « crème fraîche » « Crème de cassis ».
    "beurre": "beurre 82 mg doux",
    "farine": "farine de ble tendre froment t55",
    "farine blanche": "farine de ble tendre froment t55",
    # Le riz d'une recette se pèse cru, comme les pâtes : « 85 g de riz » par part. Sans état, l'aliment cru ;
    # « riz (cuit) » trouve le cuit.
    "riz": "riz blanc",
    "pates": "pates seches standard crues",
    "pate": "pates seches standard crues",
    "spaghetti": "pates seches standard crues",
    "tagliatelles": "pates seches standard crues",
    "penne": "pates seches standard crues",
    "macaroni": "pates seches standard crues",
    # Un ticket nomme les pâtes par leur forme : « COQUILLETTES » ne trouvait rien, « PATES COQUILLETTES » un
    # pâté.
    "coquillettes": "pates seches standard crues",
    "pates coquillettes": "pates seches standard crues",
    "penne rigate": "pates seches standard crues",
    # « pâtes cuites » rendait « Pâte à pizza cuite », sûre.
    "pates cuites": "pates seches standard cuites non salees",
    "pates crues": "pates seches standard crues",
    "sucre": "sucre blanc",
    "sucre en poudre": "sucre blanc",
    "creme": "creme de lait 30 mg epaisse",
    "creme liquide": "creme de lait 30 mg liquide",
    "creme liquide entiere": "creme de lait 30 mg liquide",
    "fromage frais": "fromage blanc aliment moyen",
    "fromage blanc": "fromage blanc aliment moyen",
    "yaourt": "yaourt lait fermente ou specialite laitiere nature",
    "yaourt nature": "yaourt lait fermente ou specialite laitiere nature",
    "jambon": "jambon cuit superieur",
    "lentilles": "lentille bouillie cuite eau",
    "lentille": "lentille bouillie cuite eau",
    "chocolat": "chocolat noir croquer tablette",
    "chocolat noir": "chocolat noir croquer tablette",
    "coulis de tomates": "tomate coulis appertise puree",
    "coulis de tomate": "tomate coulis appertise puree",
    # Le nom entier : « tomate concentre » rendait la tomate crue, sûre, que « concentré » ne contredit pas
    # sans forme écrite, et la pâte de tomates (le mot anglais traduit) un pâté (vérification du 18/12).
    "concentre de tomates": "tomate concentre appertise",
    "pate de tomates": "tomate concentre appertise",
    "huile": "huile olive vierge extra",
    # Les deux aliments les plus rattachés tombaient à côté : « sel » rendait « Sel au céleri » (658 lignes),
    # « eau » « Eau de vie » (171 lignes).
    "sel": "sel blanc alimentaire iode non fluore",
    "sel fin": "sel blanc alimentaire iode non fluore",
    "gros sel": "sel marin gris non iode non fluore",
    "fleur de sel": "sel marin gris non iode non fluore",
    "eau": "eau du robinet",
    "eau froide": "eau du robinet",
    "eau chaude": "eau du robinet",
    "eau tiede": "eau du robinet",
    "sauce soja": "sauce soja preemballee",
    "soja sauce": "sauce soja preemballee",
    # Le français courant et CIQUAL ne nomment pas la même chose : « jambon » est cuit dans une recette, et
    # « 200 g de lentilles » est un poids de lentilles sèches.
    "des de jambon": "jambon cuit superieur",
    # « Blanc » qualifie sans nommer : « jambon blanc » rendait « Jambon cru », sûr (vérification du 15/12).
    "jambon blanc": "jambon cuit superieur",
    # Sans précision, la forme de tous les jours : « pain de mie » rendait le pain au son (le nom le plus
    # court à score égal), « maïs doux » l'épi cuit plutôt que la boîte (vérification du 15/12).
    "pain de mie": "pain de mie courant",
    "mais doux": "mais doux appertise egoutte",
    # CIQUAL n'a ni l'un ni l'autre ; un mot commun choisissait le vinaigre de vin rouge et le piment frais
    # (vérification du 17/12) : le vinaigre tout court, le piment séché moulu le plus proche.
    "vinaigre de vin blanc": "vinaigre",
    "piment d espelette": "poivre de cayenne piment",
    "lait": "lait entier uht",
    "sauce tomate": "tomate coulis appertise puree",
    "eau de fleur d oranger": "eau de fleur d oranger",
    # Une boisson végétale, un sans gluten ou une « noix de » qui n'en est pas une : lus comme le lait, les
    # pâtes ou la noix qu'ils remplacent, ils portaient l'allergène qu'ils évitent, ou cachaient le leur.
    "lait d avoine": "boisson a base d avoine nature preemballee",
    "lait d amande": "boisson a l amande nature non sucree non enrichie preemballee",
    "lait de soja": "boisson au soja nature non enrichie preemballee",
    "lait de riz": "boisson au riz nature preemballee",
    "beurre de cacahuete": "beurre de cacahuete pate d arachide",
    "pates sans gluten": "pates seches sans gluten crues",
    "noix de beurre": "beurre 82 mg doux",
    "noix de saint jacques": "coquille saint jacques noix crue",
    "saint jacques": "coquille saint jacques noix crue",
    # Mesure du 14/12/2026 sur les recettes héritées : « un sachet de levure » est la levure chimique, jamais
    # la levure alimentaire ; le sucre glace est un sucre blanc, pas roux ; le chèvre frais, un fromage.
    "levure": "levure chimique poudre lever",
    "levure fraiche": "levure de boulanger compressee",
    "sucre glace": "sucre blanc",
    "chevre frais": "fromage de chevre frais lait pasteurise ou cru",
    "sauce mayonnaise": "mayonnaise preemballee",
    # Le référentiel n'a pas de bouquet garni : des herbes fraîches, pas le seul thym.
    "bouquet garni": "herbes aromatiques fraiches aliment moyen",
    # Le coeur du céleri est le pied du céleri branche, pas la boule du céleri-rave.
    "coeur de celeri": "celeri branche",
    # Vérification du 17/12 sur 42 recettes du catalogue : des aliments courants rattachés sans certitude,
    # tous à confirmer, ou à côté. Le premier mot d'« sel et poivre » dit l'assaisonnement.
    "farine t45": "farine de ble tendre froment t45",
    "farine t55": "farine de ble tendre froment t55",
    "mozzarella": "mozzarella au lait de vache",
    "lard fume": "lardon fume cru",
    "ciboulette": "ciboule ciboulette fraiche",
    "jaune d oeuf": "oeuf jaune cru",
    "blanc d oeuf": "oeuf blanc cru",
    "viande hachee de boeuf": "boeuf hache 15",
    "gousse de vanille": "vanille gousse",
    "sel et poivre": "sel blanc alimentaire iode non fluore",
    "poivre et sel": "poivre noir poudre",
    "chair de tomate": "tomate pulpe appertisee",
    "salade": "salade verte crue",
    "salade en sachet": "salade verte crue",
    # « 75 g de gingembre frais » : la ligne perd « frais », et la racine est ce qu'une recette pèse.
    "gingembre": "gingembre racine crue",
    "tahini": "tahin puree sesame",
    "tahin": "tahin puree sesame",
    # Vérification finale du 17/12 : à score égal, le nom le plus court passait devant l'aliment nommé (le
    # sucre roux, le beurre salé, le céleri-rave, la graine de coriandre, le magret, la pomme sèche) ;
    # « pamplemousse » rendait le pamplemousse chinois, et « poisson » une croquette frite. CIQUAL n'a pas de
    # poisson cru moyen : le cuit moyen tient compte des poissons gras comme des maigres, qu'une espèce
    # choisie trahirait.
    "sucre semoule": "sucre blanc",
    "beurre mou": "beurre 82 mg doux",
    "beurre pommade": "beurre 82 mg doux",
    "celeri": "celeri branche",
    "pamplemousse": "pomelo",
    "coriandre": "coriandre fraiche",
    "canard": "canard viande peau",
    "pomme": "pomme pulpe",
    "poisson": "poisson cuit",
    "fond de volaille": "bouillon de volaille deshydrate reconstitue",
    # Vérification finale du 17/12 : le nom courant que CIQUAL écrit autrement (la muscade, le bicarbonate, le
    # bœuf à braiser), ou un voisin de nom pris pour l'aliment (« bourguignon » rendait le plat, « pâte
    # d'olive » un pâté, « baie rose » un vin rosé). CIQUAL n'a ni baie rose ni poivre vert : l'épice moyenne
    # et le poivre noir ; ni beurre de noisette : la noisette, qu'il est.
    "muscade": "noix de muscade",
    "bicarbonate de sodium": "bicarbonate de soude",
    "filet de sole": "sole crue",
    "bourguignon": "boeuf pot au feu",
    "boeuf a braiser": "boeuf pot au feu",
    "beurre de noisette": "noisette",
    "pate d olive": "tapenade",
    "graine de courge": "cucurbitacees graine",
    "puree de fraise": "fraise crue",
    "baie rose": "epice aliment moyen",
    "poivre vert": "poivre noir poudre",
    # Vérification du 17/12, tour 7. CIQUAL n'a ni couenne ni sucre de canne : la poitrine, qui porte la
    # couenne, et le sucre roux, qui est de canne. La farine tout usage de ricardo est la farine courante.
    "couenne": "porc poitrine crue",
    "couenne de porc": "porc poitrine crue",
    "bouillon de poulet": "bouillon de volaille deshydrate reconstitue",
    "farine tout usage": "farine de ble tendre froment t55",
    "sucre de canne": "sucre roux",
    "sucre de canne blond": "sucre roux",
    "sucre a glacer": "sucre blanc",
    "baguette": "pain baguette courante",
    # Une recette pèse la noix de coco râpée, sèche ; à score égal, le frais passerait devant.
    "noix de coco": "noix de coco amande seche",
    # Vérification du 18/12, tour 8 : le nom courant que CIQUAL écrit autrement (la moutarde de Dijon, le
    # parmesan, la crème à 35 % à fouetter, le paleron que le Québec appelle palette), ou un voisin de nom
    # pris pour l'aliment (« poivre rose » rendait un vin rosé, « champignons » un cèpe sûr). Les noix
    # d'une recette sont des cerneaux secs ; la poudre d'amandes est d'amandes émondées.
    # CIQUAL n'a ni garam masala ni ras el hanout : l'épice moyenne, comme la baie rose.
    "moutarde de dijon": "moutarde",
    "fromage parmesan": "parmesan",
    "poivre rose": "epice aliment moyen",
    "grain de poivre rose": "epice aliment moyen",
    "garam masala": "epice aliment moyen",
    "ras el hanout": "epice aliment moyen",
    "champignon": "champignon de paris ou champignon de couche",
    "champignon blanc": "champignon de paris ou champignon de couche",
    "palette de boeuf": "boeuf paleron cru",
    "roti de palette de boeuf": "boeuf paleron cru",
    "creme 35": "creme de lait 30 mg semi epaisse uht",
    "creme 35 a fouetter": "creme de lait 30 mg semi epaisse uht",
    "creme a fouetter": "creme de lait 30 mg semi epaisse uht",
    "extrait de vanille": "vanille extrait aqueux",
    "noix": "noix sechee cerneaux",
    "poudre d amande": "amande mondee",
    "amande en poudre": "amande mondee",
    # Le Québec dit poudre à pâte la levure chimique (elle rendait un pâté) et sauce soya la sauce soja ;
    # le bœuf haché mi-maigre y a au plus 23 % de gras, le maigre 17. Le piment doux est le paprika.
    "poudre a pate": "levure chimique ou poudre a lever",
    "sauce soya": "sauce soja preemballee",
    "boeuf hache mi maigre": "boeuf hache 20",
    "boeuf hache maigre": "boeuf hache 15",
    "piment doux": "paprika",
    "chocolat noir amer": "chocolat noir a 70 cacao minimum extra degustation tablette",
    "orge perle": "orge perlee crue",
    "pleurote": "champignon pleurote crue",
    "bouillon de champignon": "bouillon de legumes deshydrate reconstitue",
    "piment de la jamaique": "epice aliment moyen",
    "nutella": "pate a tartiner chocolat et noisette",
    "chamallow": "guimauve ou marshmallow",
    "marshmallow": "guimauve ou marshmallow",
    "prosecco": "vin blanc mousseux",
    "vin mousseux": "vin blanc mousseux",
    "limoncello": "liqueur",
    "poivre du moulin": "poivre noir poudre",
    "vanille de madagascar": "vanille gousse",
    "filet anchois": "anchois",
    "epice cinq parfums": "epice aliment moyen",
    "cinq parfums": "epice aliment moyen",
    # Vérification du 18/12, tour 9 : la purée d'une recette, sans autre mot, est de pommes de terre ; elle
    # rendait une compote de pommes, sûre.
    "puree": "pomme de terre puree aliment moyen",
    # Banc du 18/12, tour 4 : 95 fiches du catalogue sur 122 sans valeurs. CIQUAL n'écrit l'origan et les
    # herbes de Provence que séchés, le chocolat pâtissier « à pâtisser », le yaourt grec « à la grecque »,
    # le nuoc-mâm en sauce du commerce ; le kirsch et l'armagnac sont des eaux-de-vie, le sel de Guérande un
    # sel gris. Ni paprika fumé, ni épices mexicaines, ni chili, ni bouillon de poule : le plus proche.
    "sucre fin": "sucre blanc",
    "chocolat patissier": "chocolat noir 40 cacao minimum patisser tablette",
    "chocolat a patisser": "chocolat noir 40 cacao minimum patisser tablette",
    "yaourt grec": "yaourt a la grecque nature",
    "origan": "origan seche",
    "herbes de provence": "herbes de provence sechees",
    "kirsch": "eau de vie",
    "armagnac": "eau de vie de vin type armagnac cognac",
    "cognac": "eau de vie de vin type armagnac cognac",
    "sel de guerande": "sel marin gris non iode non fluore",
    "sel gris": "sel marin gris non iode non fluore",
    "sel gris fin": "sel marin gris non iode non fluore",
    "nuoc mam": "sauce nuoc mam ou sauce au poisson preemballee",
    "morille": "champignon morille crue",
    "paprika fume": "paprika",
    "paprika fume en poudre": "paprika",
    "epices mexicaines": "epice aliment moyen",
    "chili en poudre": "poivre de cayenne piment",
    "bouillon de poule": "bouillon de volaille deshydrate reconstitue",
    # Vérification du 18/12, tour 10 : 32 fiches du catalogue sur 37 sans valeurs. Le riz à risotto est un riz
    # blanc, les grenailles des pommes de terre, les linguine des pâtes, la fleurette une crème liquide, les
    # « champignons bruns » des champignons de Paris, la farine de semoule une semoule fine, la mie de pain du
    # pain. CIQUAL n'a ni burrata, ni banyuls, ni macis, ni citronnelle, ni ail des ours, ni fondant : la
    # mozzarella qui l'enveloppe, le vin doux, la muscade dont il est l'écorce, les herbes fraîches, le sucre.
    # Une pâte à tarte sans autre mot est brisée ; « 50 g Pins » de HelloFresh, des pignons.
    "riz arborio": "riz blanc",
    "riz carnaroli": "riz blanc",
    "riz rond": "riz blanc",
    "riz a risotto": "riz blanc",
    "grenaille": "pomme de terre chair ferme",
    "pomme de terre grenaille": "pomme de terre chair ferme",
    "linguine": "pates seches standard crues",
    "burrata": "mozzarella au lait de vache",
    "couscous": "graine de couscous semoule de ble dur precuite crue",
    "farine de semoule": "semoule de ble dur crue",
    "mie de pain": "pain baguette courante",
    "foie gras mi cuit": "foie gras canard entier cuit",
    "banyuls": "vin doux",
    "macis": "noix de muscade",
    "citronnelle": "herbes aromatiques fraiches aliment moyen",
    "ail des ours": "herbes aromatiques fraiches aliment moyen",
    "pak choi": "chou chinois ou pak choi ou pe tsai cru",
    "champignon brun": "champignon de paris ou champignon de couche",
    "pins": "pignon de pin",
    "creme fleurette": "creme de lait 30 mg semi epaisse uht",
    "sauce poisson": "sauce nuoc mam ou sauce au poisson preemballee",
    "sauce au poisson": "sauce nuoc mam ou sauce au poisson preemballee",
    "pepites de chocolat": "chocolat noir 40 cacao minimum patisser tablette",
    "pepites de chocolat noir": "chocolat noir 40 cacao minimum patisser tablette",
    "mini tortilla": "tortilla souple a garnir a base de ble",
    "tomate roma": "tomate crue",
    "tomate mure": "tomate crue",
    "figue violette": "figue crue",
    "baton de cannelle": "cannelle poudre",
    "pate a tarte": "pate brisee crue",
    "fromage frais aux herbes": "specialite fromagere non affinee a tartiner aromatisee ail et fines herbes",
    "pate de speculoos": "speculoos",
    "fondant blanc": "sucre blanc",
}

# Le texte libre (un titre, une étape) ne se lit pas comme une ligne : un aliment n'y est reconnu que nommé en
# entier, par la tête d'un nom du référentiel ou un synonyme, jamais par ressemblance (« demi-heure » donnait
# un lait demi-écrémé). La négation porte jusqu'au prochain signe : « sans lait ni beurre ».
_CLAUSE_END: Final = re.compile(r"[,.;:!?()\n]")
_NEGATIONS: Final = frozenset({"sans", "ni"})
_ALTERNATIVE: Final = re.compile(r"\bou\b")
# Seuls, ces mots nomment dans une étape la préparation en cours, un ustensile ou un geste : « la pâte » est
# celle qu'on a faite, « le moule » va au four, « saler » est un verbe, « à cœur » une cuisson, « son jus »
# celui du plat, « battre en omelette » ou « réduire en purée » un geste. Au pluriel ou dans un nom plus long
# (« les moules », « pâte brisée »), ils restent des aliments.
_NOT_A_FOOD_ALONE: Final = frozenset({"pate", "moule", "saler", "coeur", "son", "omelette", "puree"})
# Des noms en plusieurs mots que ni la tête d'un nom ni un synonyme n'écrivent : lu mot à mot, le sucre glace
# était un sucre et une glace, qui contient du lait.
_WHOLE_NAMES: Final = frozenset({"sucre glace"})


@dataclass(frozen=True, slots=True)
class IndexedFood:
    id: UUID
    name: str
    state: str | None


@dataclass(frozen=True, slots=True)
class Candidate:
    food_id: UUID
    name: str
    confidence: Decimal  # de `THRESHOLD` à 1, au millième


@dataclass(frozen=True, slots=True)
class Recognition:
    candidates: tuple[Candidate, ...]  # le meilleur d'abord, un à `MAX_CANDIDATES`

    @property
    def food_id(self) -> UUID:
        return self.candidates[0].food_id

    @property
    def confidence(self) -> Decimal:
        return self.candidates[0].confidence


@dataclass(frozen=True, slots=True, eq=False)
class _Entry:
    food: IndexedFood
    # CIQUAL nomme « Tête, qualificatifs » : la tête est l'aliment, la queue le précise et ne peut qu'ajouter.
    head: tuple[str, ...]
    head_set: frozenset[str]
    words: frozenset[str]
    # Les mots de la tête « en trop » s'ils ne sont pas cherchés : ni état de base, ni spécification.
    countable_head: tuple[str, ...]
    penalties: frozenset[int]
    transformations: frozenset[int]
    composite: bool
    generic: bool
    cooked: bool
    dried: bool
    named_raw: bool
    canned: bool
    concentrated: bool
    plant_based: bool
    colours: frozenset[str]


@dataclass(frozen=True, slots=True)
class _Query:
    words: tuple[str, ...]
    word_set: frozenset[str]
    penalties: frozenset[int]
    transformations: frozenset[int]
    composite: bool
    forms: frozenset[WrittenForm]
    colours: frozenset[str]
    by_synonym: bool


class FoodIndex:
    """Plié une fois pour tout le référentiel ; une recherche ne score que les aliments qui partagent un mot
    avec elle, les autres valant zéro."""

    def __init__(self, foods: Iterable[IndexedFood]) -> None:
        by_word: dict[str, list[_Entry]] = {}
        phrases = {_tokens(written) for written in (*SYNONYMS, *_WHOLE_NAMES)}
        names: set[str] = set()
        for food in foods:
            entry = _entry(food)
            names.add(_fold(food.name))
            for word in entry.head_set:
                by_word.setdefault(word, []).append(entry)
            head = re.split("[,(]", food.name, maxsplit=1)[0]
            phrases.update(_tokens(alternative) for alternative in _ALTERNATIVE.split(_fold(head)))
        self._by_word: Mapping[str, tuple[_Entry, ...]] = {
            word: tuple(found) for word, found in by_word.items()
        }
        self._names = frozenset(names)
        self._phrases = frozenset(phrases - {()})
        self._longest_phrase = max(map(len, self._phrases), default=0)

    def names(self, folded: str) -> bool:
        return folded in self._names

    def sharing_a_word(self, words: Iterable[str]) -> set[_Entry]:
        return {entry for word in words for entry in self._by_word.get(word, ())}

    def phrase_at(self, tokens: Sequence[str], start: int) -> int:
        """La longueur du plus long nom d'aliment qui commence là, zéro s'il n'y en a pas."""
        for size in range(min(self._longest_phrase, len(tokens) - start), 0, -1):
            if tuple(tokens[start : start + size]) in self._phrases:
                return size
        return 0


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.translate(_LIGATURES))
    bare = "".join(char for char in decomposed if not 0x300 <= ord(char) <= 0x36F).lower()
    return _SPACES.sub(" ", _NOT_FOLDED.sub(" ", bare)).strip()


def _without_negations_nor_typos(folded: str) -> str:
    affirmed = _SPACES.sub(" ", _NEGATED_WORD.sub("", folded)).strip()
    return " ".join(_TYPOS.get(word, word) for word in affirmed.split(" "))


def recognize(
    written: str, index: FoodIndex, forms: frozenset[WrittenForm] = frozenset()
) -> Recognition | None:
    """`forms` : l'état que la ligne écrit ; un aliment qui le contredit n'est pas sûr."""
    folded = _YELLOW_CHICKEN.sub(r"\1", _MEAT_OF.sub("", _fold(written)))
    # Le nom du référentiel écrit en entier (le remplaçant que propose l'IA) se lit tel quel : « non salées »
    # y départage les pâtes cuites des crues.
    name = folded if index.names(folded) else _without_negations_nor_typos(folded)
    # Le synonyme se cherche aussi sur la forme nettoyée : « de la farine » est « farine ».
    canonical = SYNONYMS.get(name) or _synonyms_by_words().get(" ".join(_words(name))) or name
    searched = _words(canonical)
    if not searched:
        return None
    demand = " ".join((_fold(canonical), *(_DEMANDED_BY_FORM.get(form, "") for form in sorted(forms))))
    query = _Query(
        words=tuple(searched),
        word_set=frozenset(searched),
        penalties=frozenset(i for i, pattern in enumerate(_PENALTIES) if pattern.search(demand)),
        transformations=frozenset(i for i, pattern in enumerate(_TRANSFORMATIONS) if pattern.search(demand)),
        composite=_COMPOSITE.search(demand) is not None,
        forms=forms,
        colours=_colours(searched),
        by_synonym=canonical != name,
    )
    scored = [
        (score, _names_every_word(query, entry), entry)
        for entry in index.sharing_a_word(query.word_set)
        if (score := _score(query, entry)) >= float(THRESHOLD)
    ]
    # À score égal, une cible de synonyme qui écrit le nom entier d'un aliment le désigne : « coriandre
    # fraiche » perd « fraiche », mot vide, et la graine, plus courte, passait devant. Puis le frais passe
    # devant le séché que la ligne ne demande pas : « 2 pêches » rendait « Pêche, sèche », plus courte.
    named = _fold(canonical) if query.by_synonym else None
    dried_unasked = WrittenForm.DRIED not in forms
    scored.sort(
        key=lambda found: (
            not found[1],
            -round(found[0], _TIE_DIGITS),
            _fold(found[2].food.name) != named,
            dried_unasked and found[2].dried,
            len(found[2].food.name),
            found[2].food.name,
            found[2].food.id,
        )
    )
    if not scored:
        return None
    candidates = [
        Candidate(
            entry.food.id, entry.food.name, _confidence(score if complete else min(score, _UNSURE_CEILING))
        )
        for score, complete, entry in scored[:MAX_CANDIDATES]
    ]
    if _unrivalled(query, scored):
        candidates[0] = replace(candidates[0], confidence=max(candidates[0].confidence, _SURE))
    return Recognition(tuple(candidates))


def _unrivalled(query: _Query, scored: Sequence[tuple[float, bool, _Entry]]) -> bool:
    """Le premier porte tous les mots écrits, sauf ceux qui le décrivent ; sa tête ne dit rien qu'ils ne
    disent ; il n'est ni transformé ni préparé sans que la recette le demande ; il ne contredit pas la forme
    écrite ; aucun autre aliment qui les porte ne le vaut : il est sûr, même sous `SURE_CONFIDENCE`. Son score
    n'est alors bas que parce que CIQUAL range les mots écrits dans la queue du nom (« filet mignon de porc »
    est « Porc, filet mignon, cru » à 0,62), ou qu'il ne dit pas comment la recette le choisit ou le compte
    (« gousse d'ail », « persil plat »). Un synonyme a déjà décidé : sous `SURE_CONFIDENCE`, son doute est
    voulu (des lentilles se pèsent sèches ou cuites)."""
    score, _, entry = scored[0]
    return (
        not query.by_synonym
        and _names_all_but_descriptions(query, entry)
        and query.word_set.issuperset(entry.countable_head)
        and entry.penalties <= query.penalties
        and entry.transformations <= query.transformations
        and not _contradicts(query.forms, entry)
        and not any(
            round(other, _TIE_DIGITS) >= round(score, _TIE_DIGITS)
            and _names_all_but_descriptions(query, rival)
            for other, _, rival in scored[1:]
        )
    )


def _names_all_but_descriptions(query: _Query, entry: _Entry) -> bool:
    return _names_every_word(query, entry, ignored=_DESCRIPTIONS)


def named_in_text(text: str, index: FoodIndex, covered: Iterable[str] = ()) -> tuple[Candidate, ...]:
    """Les aliments qu'un titre ou une étape nomme, chacun une fois, dans l'ordre du texte ; ceux qui suivent
    « sans » ou « ni » n'y sont pas, ni ceux dont un nom de `covered` (les lignes de la recette) porte tous
    les mots : « le lait » d'une étape y reprend le lait d'avoine d'une ligne, que la ligne juge déjà."""
    lines = [frozenset(_tokens(name)) for name in covered]
    named: dict[UUID, Candidate] = {}
    for clause in _CLAUSE_END.split(text):
        words = _fold(clause).split(" ")
        tokens = [_stem(word) for word in words]
        start = 0
        while start < len(tokens):
            if words[start] in _NEGATIONS:
                start = _after_negation(words, tokens, start + 1, index)
                continue
            size = index.phrase_at(tokens, start)
            if not size:
                start += 1
                continue
            phrase = tokens[start : start + size]
            found = (
                None
                if (size == 1 and words[start] in _NOT_A_FOOD_ALONE)
                or any(line.issuperset(phrase) for line in lines)
                else recognize(" ".join(words[start : start + size]), index)
            )
            if found is not None:
                named.setdefault(found.food_id, found.candidates[0])
            start += size
    return tuple(named.values())


def named_by_head[K](text: str, names: Mapping[K, str]) -> tuple[K, ...]:
    """Ceux de `names` (des noms du référentiel) qu'un texte nomme par leur tête, dans l'ordre du texte : le
    premier mot du nom, et ce que « de » y lie (« pomme de terre », « huile d'olive ») ; ses précisions
    (« noir », « à croquer ») ne comptent pas. Une tête plus longue au même endroit l'emporte : « pommes de
    terre » ne nomme pas la pomme ; ce qui suit « sans » ou « ni » n'est pas nommé. Une tête nomme chaque
    nom qui la porte : « poulet » nomme la cuisse comme le filet."""
    folded = _fold(text).split(" ")
    words = tuple(_stem(word) for word in folded)
    by_head: dict[tuple[str, ...], list[K]] = {}
    for key, name in names.items():
        by_head.setdefault(_head(name), []).append(key)
    found: dict[K, int] = {}
    covered: set[int] = set()
    for head in sorted(by_head, key=len, reverse=True):
        spans = (range(start, start + len(head)) for start in range(len(words) - len(head) + 1))
        span = next((s for s in spans if covered.isdisjoint(s) and words[s.start : s.stop] == head), None)
        if head and span is not None:
            covered.update(span)
            if not _negated(folded, span.start):
                found.update(dict.fromkeys(by_head[head], span.start))
    return tuple(sorted(found, key=found.__getitem__))


def _negated(words: Sequence[str], start: int) -> bool:
    for word in reversed(words[:start]):
        if word in _NEGATIONS:
            return True
        if word not in _STOP_WORDS and len(word) > 1:
            return False
    return False


def _head(name: str) -> tuple[str, ...]:
    words = _tokens(name.split(",", 1)[0])
    end = 1
    while end + 1 < len(words) and words[end] in ("de", "d"):
        end += 2
    return words[:end]


def _after_negation(words: Sequence[str], tokens: Sequence[str], start: int, index: FoodIndex) -> int:
    """Où reprendre après ce que la négation écarte : ses déterminants, puis un nom d'aliment ou un mot."""
    while start < len(words) and (words[start] in _STOP_WORDS or len(words[start]) == 1):
        start += 1
    return start + max(1, index.phrase_at(tokens, start))


@cache
def _synonyms_by_words() -> Mapping[str, str]:
    """Une clé se cherche aussi sans ses articles : « lait de soja bio » trouve « lait de soja ». Celle qui
    perdrait un mot qui porte le sens (« fromage frais » n'est pas « fromage ») ne se réduit pas."""
    return {
        " ".join(_words(key)): target
        for key, target in SYNONYMS.items()
        if all(len(word) == 1 or word in _ARTICLES or word not in _STOP_WORDS for word in key.split(" "))
    } | dict(SYNONYMS)


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_stem(word) for word in _fold(text).split(" ") if word)


def stems(text: str) -> tuple[str, ...]:
    """Les mots d'un texte comme l'index les compare : pliés, sans leur pluriel."""
    return _tokens(text)


def _score(query: _Query, entry: _Entry) -> float:
    """Moyenne harmonique du rappel (ai-je retrouvé ce que je cherche ?) et de la précision (la cible
    parle-t-elle d'autre chose ?) ; seul ce que la recette n'a pas demandé est pénalisé. Le calcul suit
    l'original opération par opération : les flottants, donc les départages, sont les mêmes."""
    shared = [word for word in query.words if word in entry.head_set]
    # Un qualificatif ne nomme l'aliment qu'avec un autre mot cherché, de sa tête ou de sa queue : « coeur de
    # bœuf » est « Coeur, boeuf, cru », « coeur de céleri » n'est pas « Coeur, porc, cru ».
    named = [word for word in query.words if word not in _QUALIFIERS and word in entry.words]
    if not shared or not named:
        return 0.0
    common = len(shared)
    extra = sum(1 for word in entry.countable_head if word not in query.word_set)
    recall = common / len(query.words)
    precision = common / max(1, common + extra)
    score = (2 * recall * precision) / (recall + precision)

    if entry.penalties - query.penalties:
        score *= _PENALTY_FACTOR
    if entry.transformations - query.transformations:
        score *= _TRANSFORMATION_FACTOR
    if entry.composite and not query.composite:
        score *= _COMPOSITE_FACTOR
    # Les facteurs un à un, dans l'ordre de l'original : le même flottant au dernier bit.
    if entry.generic:
        score *= _GENERIC_FACTOR
    if entry.cooked and WrittenForm.COOKED not in query.forms:
        score *= _COOKED_FACTOR
    if entry.head[0] == query.words[0]:
        score *= _LEADING_WORD_FACTOR
    in_tail = sum(1 for word in query.words if word not in entry.head_set and word in entry.words)
    if in_tail:
        score *= 1 + _TAIL_WORD_BONUS * in_tail
    if _contradicts(query.forms, entry) or _other_colour(query, entry):
        score *= _CONTRADICTED_FACTOR
    return score


def _names_every_word(query: _Query, entry: _Entry, ignored: frozenset[str] = frozenset()) -> bool:
    if query.by_synonym:
        return True
    return not _other_colour(query, entry) and all(
        word in entry.words
        or word in ignored
        or word in _QUALIFIERS
        or word in _BASE_STATE
        or _SPECIFICATION.fullmatch(word)
        or _WRITTEN_FORM_WORD.fullmatch(word)
        for word in query.words
    )


def _other_colour(query: _Query, entry: _Entry) -> bool:
    return bool(query.colours and entry.colours and query.colours.isdisjoint(entry.colours))


def _colours(words: Iterable[str]) -> frozenset[str]:
    return frozenset(_COLOURS[word] for word in words if word in _COLOURS)


def _contradicts(forms: frozenset[WrittenForm], entry: _Entry) -> bool:
    """Cuit, en conserve ou égoutté n'est ni sec ni cru (« Pâtes sèches, cuites » est cuit) ; cru n'est ni
    cuit ni appertisé ; sec, concentré et végétal doivent être écrits dans le nom de l'aliment."""
    prepared = forms & {WrittenForm.COOKED, WrittenForm.CANNED, WrittenForm.DRAINED}
    return bool(
        (prepared and not entry.cooked and (entry.dried or entry.named_raw))
        or (WrittenForm.RAW in forms and (entry.cooked or entry.canned))
        or (WrittenForm.DRIED in forms and not entry.dried)
        or (WrittenForm.CONCENTRATED in forms and not entry.concentrated)
        or (WrittenForm.PLANT_BASED in forms and not entry.plant_based)
    )


def _entry(food: IndexedFood) -> _Entry:
    words = _words(food.name)
    folded = _fold(food.name)
    head = tuple(dict.fromkeys(_words(re.split("[,(]", food.name, maxsplit=1)[0]) or words))
    affirmed = _NEGATED.sub("", food.name)
    return _Entry(
        food=food,
        head=head,
        head_set=frozenset(head),
        words=frozenset(words),
        countable_head=tuple(
            word for word in head if word not in _BASE_STATE and not _SPECIFICATION.fullmatch(word)
        ),
        penalties=frozenset(i for i, pattern in enumerate(_PENALTIES) if pattern.search(affirmed)),
        transformations=frozenset(
            i for i, pattern in enumerate(_TRANSFORMATIONS) if pattern.search(affirmed)
        ),
        composite=_COMPOSITE.search(_fold(_HEAD_END.split(food.name, maxsplit=1)[0])) is not None,
        generic=_GENERIC.search(food.name) is not None,
        cooked=food.state == _COOKED,
        dried=_DRIED.search(folded) is not None,
        named_raw=_NAMED_RAW.search(folded) is not None,
        canned=_CANNED.search(folded) is not None,
        concentrated=_CONCENTRATED.search(folded) is not None,
        plant_based=_PLANT_BASED.search(folded) is not None,
        colours=_colours(words),
    )


def _words(text: str) -> list[str]:
    return [_stem(word) for word in _fold(text).split(" ") if len(word) > 1 and word not in _STOP_WORDS]


def _stem(word: str) -> str:
    """Le pluriel en -s/-x et rien de plus : mesuré sur le corpus, une lemmatisation n'apportait rien."""
    if len(word) <= 3:
        return word
    if word.endswith("eaux"):  # avant « aux » : « poireaux » n'est pas « poireal »
        return word[:-1]
    if word.endswith("aux"):
        return word[:-3] + "al"
    if word.endswith(("x", "s")):
        return word[:-1]
    return word


def _confidence(score: float) -> Decimal:
    """Les bonus multiplient et dépassent 1 ; une confiance se lit entre 0 et 1, et la base le vérifie."""
    return Decimal(min(1.0, score)).quantize(_CONFIDENCE_STEP, rounding=ROUND_HALF_UP)
