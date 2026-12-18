"""Ce qu'une étape écrite dit d'elle-même, sans modèle (spec Cuisiner § 4.5, § 8.2) : pur, port de
`analyserEtape` (`worker/src/etape.ts`).

Le verbe, l'appareil, la durée, la température et la nature d'une étape se lisent dans son texte, puis
dans le référentiel des durées (`default_duration`) : une durée écrite est `written`, celle du référentiel
`estimated`, jamais l'une pour l'autre. Une phrase qui ne décrit aucun geste (« Bon appétit ! ») n'est pas
une action : elle n'a ni durée ni nature. Les réponses sont celles de l'original, étape pour étape
(`tests/fixtures/generees/etapes.json`), sauf ces écarts voulus :

- une durée, une température ou des grammes ne s'écrivent qu'en chiffres 0 à 9 ;
- un verbe du référentiel est un texte, pas un motif : ses caractères spéciaux sont échappés ;
- un verbe en -er ne se lit pas dans le nom qui porte son radical (« plat à gratin » n'est pas « gratiner ») ;
- « mets » et « bats » sont mettre et battre, « servez » est servir ;
- le geste se lit en tête de proposition (après un point, une virgule, « et » ou « puis ») : le verbe à
  appareil, puis dans une attente le verbe qui attend, puis le premier écrit (« mixez le cabillaud cuit » est
  mixer, pas cuire ; « salez et poivrez » est saler) ; un appareil nommé plus loin ne fait pas le geste
  (« coupez le reblochon… il gratinera pendant la cuisson ») ;
- un préchauffage dit en passant laisse le geste aux autres verbes de l'étape ; « pendant ce temps » et « en
  attendant » ne disent ni une attente ni un geste ;
- de deux verbes lus au même endroit, le plus long est le geste (« dorer à l'œuf » est badigeonner, « faire
  tremper les cookies dans le sirop » imbiber) ; un verbe en -re à la 3e personne (« le fond qui vous
  attend ») ou qui suit « avant de » (« juste avant de servir, coupez ») ne l'est pas ;
- aucune température n'est supposée : l'original en cherchait une sous le nom du verbe parmi des noms de
  préparation (« gratin »), qu'aucun verbe ne porte ; une température non écrite reste inconnue ;
- ce qui va au froid attend, même sans « laisser » (« mettre dans le frigo 2 heures », « placer au frai »),
  comme « attendre » et « patienter » ; un geste écrit avant l'attente ne l'annule pas, mais une attente sans
  durée écrite, hors de la proposition du geste (« étaler…, et mettre le tout au frigo »), laisse l'étape à
  tes mains ;
- une attente sans verbe du référentiel ni durée écrite (« laissez à température ambiante ») est un repos,
  estimé : sans minutes, elle ôtait son temps à la recette ;
- cuire à la poêle, au gaufrier ou des deux côtés se surveille, comme ce qui se retourne ou se remue sur le
  feu, ce qui se remue « tout en remuant » ou « sans cesser de fouetter », et ce qu'on cuit « en
  surveillant » hors du four ou d'un robot ;
- « 45 min au four », sans verbe, est enfourner ;
- un participe qui dit un état n'est pas le geste (« lorsque le rôti est cuit, le sortir »), ni l'état visé
  (« jusqu'à ce que le mélange blanchisse »), ni le froid d'où l'on sort un aliment (« sortez le beurre du
  réfrigérateur ») ;
- un nom qui porte le radical d'un verbe en -er, après un article, n'est pas ce verbe (« les tranches ») ;
- les durées d'une étape s'ajoutent, sauf celle qui date l'étape (« au bout de ces 3 heures »), qui revient
  (« toutes les 5 minutes »), qui est l'autre choix (« ou 1 h », « voire 1 h 30 ») ou une borne (« sans
  dépasser 2 heures ») ; les heures qui précèdent le service (« 6 heures avant de servir ») attendent, sauf
  quand une étape suivante écrit cette attente (« réservez au frais 6 heures ») ;
  « 20 ou 25 minutes » et « 1 h 15 à 1 h 30 » en valent le milieu ; « quelques heures » en vaut deux et
  « quelques minutes » cinq ; une durée par crêpe compte chaque crêpe ;
- une nuit est une durée ; « air-fryer » s'écrit aussi avec un trait d'union, « sous pression » dit
  l'autocuiseur ;
- une attente entre parenthèses ne fait pas attendre l'étape (« déposer le beurre (laisser le refroidir) ») ;
- « 1/2 heure », « 3/4 d'heure » ou « ½ heure » sont des fractions d'heure, pas « 2 heures » ;
- un verbe d'attente du référentiel (« réfrigérer », « mariner ») attend en tête de proposition, sans
  « laisser » ; ce qui s'égoutte attend aussi ; quand une étape écrit ses durées, elle attend si ses
  attentes durent au moins autant que le reste (« laissez mariner 1 heure… laissez mijoter 30 minutes ») ;
  une attente l'emporte alors sur le verbe d'un appareil qui ne chauffe pas (« mixer… puis réfrigérer ») ;
- ce qui sort du four ne le prend pas (« sortez le flan du four… au frais 12 heures ») ; sortir un plat laisse
  le geste au verbe qui le suit en tête de proposition (« les sortir du air-fryer et les servir ») et ne donne
  pas d'appareil à l'étape ;
- l'autre choix n'est pas l'ustensile du geste (« sur feu doux ou au micro-ondes »), ni l'appareil qui manque
  (« si vous n'avez pas de micro-ondes », « à défaut de ») ; le robot culinaire, ou ménager, est le mixeur ;
  « à feu doux » ou « sur le feu » disent les plaques, pas « une plaque », qui va au four ; le four
  préchauffé en passant ne prend l'étape que si elle n'écrit pas d'autre appareil ni ne cuit dans l'eau
  (« portez le bouillon à ébullition »), et sa température va à l'étape qui l'occupe ;
- des oignons qui fondent, ou ce qu'on ajoute dans la poêle ou le wok chauds, se surveillent ;
- une vitesse, le sens inverse ou le Varoma disent le robot cuiseur sans qu'il soit nommé ;
- lue dans sa recette (`read_in_order`), « cuire » sans ustensile écrit, dans le four qu'une étape a
  préchauffé et qu'aucune n'a pris depuis, est enfourner, sauf dans l'eau ou à feu doux ; « enfourner »
  sans durée laisse son étape à ses autres gestes quand l'étape suivante écrit la cuisson ; l'attente qui
  ouvre une étape (« au bout de 2 h, grattez ») compte quand l'étape d'avant n'écrit pas de durée et
  qu'aucune n'a écrit celle-là, et le geste qui la suit, même sans virgule, est en tête de proposition ;
- une durée par face (« 1 minute sur chaque face », « de chaque côté ») compte les deux ; ce qu'on arrose
  sur le feu se surveille ; « attendrir les oignons » n'est pas attendre ; un geste laissé au choix (« si
  désiré », « facultatif ») n'est pas de l'étape ; « la température du four » ne le libère pas, et le
  couvercle d'une cocotte n'est pas sur le feu ;
- un geste qui part au four (« couvrir et cuire au four 1 h 30 ») attend comme celui qui part au froid ;
  dans une étape qui attend surtout, toute durée écrite d'un geste qui n'attend pas et ne cuit pas seul est
  à tes mains, même sur le feu (« cuire 1 minute en remuant ») ou, sur le feu, d'un verbe que le référentiel
  ne connaît pas (« à feu moyen, attendrir 3 minutes ») ;
- une fourchette en deux unités (« 45 min à 1 h 30 », « entre 30 min et 1 h ») en vaut le milieu ; une
  durée par poids (« 30 min par livre ») est une règle, pas la cuisson ; un adjectif entre le nombre et
  l'unité (« 1 bonne heure », « une petite demi-heure ») ne l'efface pas ; ce qui reste « four éteint »
  attend ;
- « pour faire cuire » ou « pour laisser » ouvrent une proposition ; sans durée écrite, un geste de main
  mené « jusqu'à ébullition », ou remué sur un feu réglé, cuit sur les plaques ;
- une puce sans geste ni durée (« - sauce bolognaise ») n'est pas une étape ;
- une étape aux mains sans durée écrite dure chacun de ses gestes de main, une fois par verbe ; un geste
  qu'on ne fait pas (« sans les éplucher ») ou laissé au choix (« ou sortez du sac ») n'en est pas un ;
- lue dans sa recette, la température du four qu'une étape fait chauffer va à l'étape qui l'occupe ;
- « un plat allant au four » ne met pas le geste au four : on remplit le plat avant de l'enfourner ;
- une durée conseillée (« au mieux une nuit », « idéalement 2 heures ») ne s'ajoute pas à la durée écrite :
  elle ne compte que seule ;
- « cuire » sans ustensile écrit, à une température de four (100 °C et plus, « four 180 », thermostat), est
  enfourner, sauf celle du sucre, de l'huile ou à cœur ; un nombre nu après « four » est sa température ;
- « une fois la feta dorée » dit un état, pas le geste ; sortir un plat d'un appareil (« sortez-les du air
  fryer ») ne fait pas de l'appareil le geste, qui reste sortir ;
- ajouter un bouillon « jusqu'à ce que le riz l'ait absorbé » cuit sur les plaques et se surveille ;
- « laissez ainsi », « telle quelle » ou « comme ça » attendent comme « laissez reposer ».
"""

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from popote_api.domain.recipes.durations import StepNature, TimeOrigin

# « saler » donne « sal », et un préfixe aussi court attrape « saladier » : sous cette longueur, les formes
# du verbe s'énumèrent.
_SHORT_STEM: Final = 5
# L'impératif est en tête de proposition : un verbe lu là décrit le geste, plus loin il peut décrire un
# aliment (« les poivrons coupés en lanières »). Une phrase enchaîne ses gestes après un point, une virgule,
# « puis » ou « et ». « Baisser le feu pour faire cuire » dit son geste après « pour ».
_HEAD_WORDS: Final = 4
_CLAUSE_BREAK: Final = re.compile(
    r"[.;:!?,]|\b(?:puis|et)\b|\bpour\b(?=\s+(?:(?:les?|la)\s+|l\W\s*)?(?:faire|laisser)\b)"
)
# Passé le premier mot d'une proposition, un verbe n'est le geste qu'à l'infinitif ou à l'impératif
# (« faites-le dorer ») : « les mini poireaux cuits » décrit un aliment.
_INFINITIVE_OR_IMPERATIVE: Final = re.compile(r"(?:er|ir|re|ez|faites)$")
# Préchauffer en passant laisse faire les gestes de la même étape pendant que l'appareil chauffe.
_PREHEATING_VERB: Final = "préchauffer"
# Sortir un plat le prépare au geste qui suit (« le sortir du plat et le découper ») ; seul, il prend une
# minute, sans l'appareil qu'il vide.
_TAKING_OUT_VERB: Final = "sortir"
# « 45 min au four », sans verbe : le four cuit seul.
_IN_THE_OVEN: Final = re.compile(r"\bau\s+four\b")
_BAKING_VERB: Final = "enfourner"
_OVEN: Final = "four"
# « Faites cuire 7 heures à 170 °C » : sans ustensile écrit, une cuisson à cette chaleur se fait au four ; pas
# celle du sucre, de la friture ou d'une viande mesurée à cœur.
_OVEN_MINIMUM_CELSIUS: Final = 100
_NOT_AN_OVEN_HEAT: Final = re.compile(
    r"\b(?:le|du)\s+sucre\b|\bsirop\b|\bcaramel\b|\bdans\s+(?:l\W?\s*|un\s+bain\s+d\W?\s*)huile\b"
    r"|\bfriture\b|\ba\s+coeur\b|\bthermometre\b|\bsonde\b"
)
_GRAMS_PER_STEP: Final = Decimal(250)
_MAXIMUM_FACTOR: Final = Decimal(3)
_TENTH: Final = Decimal("0.1")
_UNIT: Final = Decimal(1)

# Les appareils du référentiel des durées ne sont pas ceux que l'on coche : une poêle et une casserole
# occupent chacune un feu, et c'est « plaques » que l'on coche.
_CATALOGUE_APPLIANCES: Final = {"poele": "plaques", "casserole": "plaques", "plaque": "plaques"}
# Le plus précis d'abord.
_WRITTEN_APPLIANCES: Final = tuple(
    (re.compile(pattern), appliance)
    for pattern, appliance in (
        (r"\bair[-\s]?fry(?:er|euse)|friteuse\s+(?:sans|a)\s+huile", "air_fryer"),
        (r"\bmicro[-\s]?ondes?\b", "micro_ondes"),
        (r"\b(?:autocuiseur|cocotte[-\s]minute|cookeo)\b|\bsous\s+pression\b", "autocuiseur"),
        (r"\b(?:thermomix|robot\s+cuiseur|companion)\b", "robot_cuiseur"),
        # Le robot culinaire, ou ménager, hache et mixe sans chauffer.
        (r"\b(?:blender|mixeur|mixer\s+plongeant|robot\s+(?:culinaire|menager))\b", "blender"),
        (r"\b(?:batteur|fouet\s+electrique|robot\s+pat)", "batteur"),
        # Une recette pour robot cuiseur ne le nomme pas à chaque étape, elle donne ses réglages. Un blender
        # ou un batteur a aussi des vitesses : nommés, ils passent avant.
        (r"\bvitesse\s+(?:[0-9]|cuillere|mijotage|turbo)|\bsens\s+inverse\b|\bvaroma\b", "robot_cuiseur"),
        (r"\bfour\b(?!\s*(?:chette|nir))", "four"),
        # « Une plaque » garnie de papier va au four ; les feux se nomment par ce qui les chauffe.
        (r"\b(?:poele|sauteuse|wok|casserole|faitout|fait[-\s]tout|cocotte|marmite)", "plaques"),
        (r"\bplaques?\s+(?:(?:a|de)\s+(?:induction|gaz)\b|electriques?\b)|\bvitroceramique", "plaques"),
        (r"\ba\s+feu\s+(?:tres\s+)?(?:doux|moyen|vif|fort)\b|\bsur\s+(?:le\s+|un\s+)?feu\b", "plaques"),
    )
)

# « 1 h 15 à 1 h 30 », « 1 h 30 », « 10 à 15 minutes » ou « 20 ou 25 minutes », « 1/2 heure », « 25 min »,
# puis les durées écrites en toutes lettres. À la même place, la plus longue écriture d'abord. « 1 bonne
# heure » ou « un petit quart d'heure » valent leur nombre.
_ROUGHLY: Final = r"(?:(?:bon|petit|gros|long)(?:ne|e|se|ue)?s?\s+)?"
_DURATION: Final = re.compile(
    r"(?P<low_hours>[0-9]+)\s*h(?:eures?)?\s*(?P<low_minutes>[0-9]{1,2})?\s*(?:a|-|ou)"
    r"\s*(?P<high_hours>[0-9]+)\s*h(?:eures?)?\s*(?P<high_minutes>[0-9]{1,2})?\b"
    r"|(?P<hours>[0-9]+)\s*h(?:eures?)?\s*(?P<and_minutes>[0-9]{1,2})\b"
    r"|(?P<low>[0-9]+)\s*(?:a|-|et|ou)\s*(?P<high>[0-9]+)\s*(?P<span_unit>min|minutes?|h|heures?)\b"
    r"|(?P<numerator>[0-9]+)\s*/\s*(?P<denominator>[1-9][0-9]?)\s*(?:d\W?\s*)?"
    r"(?P<fraction_unit>h|heures?|min|minutes?)\b"
    r"|(?P<amount>[0-9]+(?:[.,][0-9]+)?)\s*"
    + _ROUGHLY
    + r"(?P<unit>min|minutes?|mn|h|heures?|secondes?|sec)\b"
    r"|\b(?P<half_hour>une?\s+" + _ROUGHLY + r"demi[-\s]heure)\b"
    r"|\b(?P<quarter_hour>un\s+" + _ROUGHLY + r"quart\s+d.?\s*heure)\b"
    r"|\b(?P<one_hour>une\s+" + _ROUGHLY + r"heure)\b"
    r"|\b(?P<night>(?:une|1|la)\s+nuit)\b"
    r"|\b(?P<some_hours>quelques\s+heures)\b"
    r"|\b(?P<some_minutes>quelques\s+minutes)\b"
)
_WORDED_MINUTES: Final = {
    "half_hour": Decimal(30),
    "quarter_hour": Decimal(15),
    "one_hour": Decimal(60),
    # Ce qui passe la nuit au frais y reste huit heures au moins.
    "night": Decimal(480),
    # « Quelques heures au frigo » se lit au moins deux heures : sans durée, l'étape en comptait une ou vingt.
    "some_hours": Decimal(120),
    # Et « quelques minutes » cinq : sans durée, le repos d'une levure en comptait trente.
    "some_minutes": Decimal(5),
}
# Une durée qui date l'étape (« au bout des 25 minutes », « au bout de ces 3 heures »), qui revient
# (« toutes les 5 minutes »), qui est l'autre choix (« ou 1 h », « voire 1 h 30 ») ou une borne (« sans
# dépasser 2 heures ») ne s'ajoute pas à ce que dure l'étape.
_NOT_THE_STEP_LENGTH_BEFORE: Final = re.compile(
    r"(?:\b(?:au\s+bout\s+(?:de|des|du|d)|apres)(?:\W+(?:ces|ses|cette|les))?"
    r"|\btou(?:te)?s\s+les|\bou|\bvoire?|\bsans\s+depasser)\W*$"
)
# « Au bout de 2 h, grattez » ouvre l'étape sur une attente : quand l'étape d'avant ne l'a pas écrite
# (« placer au congélateur »), elle n'est écrite que là.
_OPENING_WAIT: Final = re.compile(r"^\W*(?:au\s+bout\s+d\W?e?|apres)\s*")
# « avant de », « avant d'y », « avant de les » : ce qui suit vient plus tard.
_BEFORE: Final = r"\bavant\s+d(?:e\s+|\W\s*)(?:(?:les|le|la|leur|y|en)\s+|l\W\s*)?"
# « 6 heures avant de servir, démoulez » : en tête de proposition, ces heures attendent le service, sans toi ;
# « cuire 10 minutes avant de servir » cuit.
_BEFORE_SERVING: Final = re.compile(
    rf"(?:^|(?<=[.;:!?,]))\W*(?:{_DURATION.pattern})\W*{_BEFORE}(?:servir|deguster)\b"
)
_NOT_THE_STEP_LENGTH_AFTER: Final = re.compile(r"\W*avant\s+la\s+fin\b")
# « 1 h 30 minimum, au mieux une nuit » : la durée conseillée ne compte que si l'étape n'en écrit pas d'autre.
_ADVISED_BEFORE: Final = re.compile(r"\b(?:au\s+mieux|idealement|de\s+preference|si\s+possible)\W*$")
# « 30 min par livre » est la règle d'où vient la cuisson écrite à côté (« 1 h 30 »), pas une durée de plus.
_PER_WEIGHT: Final = re.compile(
    r"\s*(?:par|au)\s+(?:livre|demi[-\s]?kilo|kilo|kg)\b|\s*par\s+[0-9]+\s*(?:g|gr|grammes?|kg|kilos?)\b"
)
# « entre 30 min et 1 h », « de 45 min à 1 h 30 » : deux durées écrites chacune avec son unité font une
# fourchette. Sans « entre », « et » ajoute (« 1 heure et 30 minutes »).
_SPAN_JOIN: Final = re.compile(r"\s*(?:a|-)\s*")
_BETWEEN_JOIN: Final = re.compile(r"\s*et\s*")
_BETWEEN: Final = re.compile(r"\bentre\s*$")
# Ce qui se retourne cuit sa durée sur chaque face : « 1 minute sur chaque face » en dure deux.
_EACH_FACE: Final = re.compile(
    r"\s*(?:environ\s+)?(?:(?:sur|de|pour)\s+)?(?:chaque|(?:les|des)\s+(?:deux|2)|par)\s+(?:faces?|cotes?)\b"
)
# La poêle ou le gaufrier ne cuit qu'une pièce à la fois : « 2 minutes par crêpe » se répète pour chacune.
_PER_PIECE: Final = re.compile(r"\s*(?:par|pour\s+chaque)\s+(?:crepe|galette|gaufre|pancake|blini)s?\b")
# « 225 ° » ou « 180° » sont des degrés Celsius ; « 350 °F » n'en est pas.
_DEGREES: Final = re.compile(r"([0-9]{2,3})\s*(?:°(?!\s*f\b)|c\b)|\b([0-9]{2,3})\s*degres?")
_THERMOSTAT: Final = re.compile(r"\bth(?:ermostat)?\.?\s*([0-9]{1,2})\b")
# « Préchauffez le four 180 (Th7) », « votre four à 200 » : le nombre nu qui suit le four est en degrés, et
# passe avant le thermostat qui le traduit. « au four 150 minutes » est une durée.
_OVEN_DEGREES: Final = re.compile(
    r"\bfour\s+(?:a\s+)?([12][0-9]{2})\b(?!\s*(?:min|mn|h\b|heures?|sec|g\b|gr|grammes?|kg|ml|cl|l\b|°\s*f\b))"
)
# Le thermostat français vaut 30 °C par cran : une convention, universelle dans les recettes.
_DEGREES_PER_NOTCH: Final = 30
_GRAMS: Final = re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*(kg|kilos?|g|gr|grammes?)\b")

# Une étape où l'on attend, et rien d'autre, n'est pas du travail : « laissez décongeler 2 heures » n'a pas de
# verbe du référentiel mais une durée, qui comptait deux heures de cuisine. Un geste dans la même phrase rend
# la main.
_WAITING: Final = re.compile(
    r"\b(laisse[rz]?|laissant|reserve[rz]?|patiente[rz]?)\b.{0,40}\b(repose|reposer|refroidi|refroidir|decongel"
    r"|tiedir|lever|pousser|mariner|macerer|infuser|prendre|figer|durcir|degorger|dessale|tremper|egoutter"
    r"|au frais|au froid|au refrigerateur|au frigo|a temperature ambiante|four eteint)"
    r"|\b(?:attendre|attendez|patienter|patientez)\b"
    # « Laissez ainsi une demi-heure », « laissez-la telle quelle 30 minutes ».
    r"|\blaisse[rz]?\b(?:\W+(?:les?|la|l))?\W+(?:ainsi|tel(?:le)?s?\s+quel(?:le)?s?|comme\s+(?:ca|cela))\b"
)
_WAITING_HEADER: Final = re.compile(r"^\s*(repos|attente|temps de (repos|pousse|levee|pause))\b")
# Au froid, on attend, que la phrase dise « laisser » ou non : « mettre dans le frigo 2 heures ».
_IN_THE_COLD: Final = re.compile(
    r"\b(?:au|dans\s+(?:le|un))\s+(?:frigo|refrigerateur|congelateur)\b|\bau\s+(?:frais?|froid)\b"
)
# Un geste qui suit l'attente la rompt ; celui qui la précède est fait avant (« mélanger, puis laisser
# reposer »).
_HANDS_STILL_BUSY: Final = re.compile(r"\b(remu|fouett|melang|tourn|surveill|arros|retourn|verifi)")
# « Pendant ce temps » ou « en attendant » disent quand vient le geste, ni une attente ni un verbe.
_MEANWHILE: Final = re.compile(r"\bpendant\s+ce\s+temps\b|\ben\s+attendant\b")
_OPENING_MEANWHILE: Final = re.compile(r"^\W*(?:pendant\s+ce\s+temps|en\s+attendant)\b")
# « (laisser le refroidir un peu avant de l'incorporer) » dit comment préparer un ingrédient, pas l'étape.
_ASIDE: Final = re.compile(r"\([^)]*\)")
# Ce qui cuit à la poêle ou au gaufrier se retourne ou se sort à point : on le surveille, à la différence de
# ce qui cuit dans l'eau de la casserole. Ce qui se retourne ou se remue sur le feu se surveille, quel que
# soit le verbe (« faire chauffer une poêle… avant de la retourner », « faites-les rissoler en remuant »).
_COOKING_VERB: Final = "cuire"
_ON_THE_HEAT: Final = "plaques"
_MICROWAVE: Final = "micro_ondes"
_PAN: Final = re.compile(r"\b(?:poele|sauteuse|wok|plancha|crepiere|gaufrier|appareil\s+a\s+gaufres)")
_FLIPPED: Final = re.compile(
    r"\b(?:chaque|des\s+(?:deux|2)|les\s+(?:deux|2))\s+(?:cotes?|faces?)\b|\bretourn"
)
# Ce qu'on fait rissoler en remuant, ou qu'on arrose de son beurre, se surveille ; ce qu'on « laisse mijoter
# en remuant » ne se remue que de temps en temps.
_STIRRED: Final = re.compile(r"\ben\s+(?:remuant|melangeant|tournant|fouettant|arrosant)\b|\bremue[rz]?\b")
_LEFT_TO_COOK: Final = re.compile(r"\blaisse[rz]?\b")
# … sauf « tout en remuant » ou « sans cesser de fouetter », qui ne laissent pas le feu.
_STIRRED_THROUGHOUT: Final = re.compile(
    r"\btout\s+en\s+(?:remuant|melangeant|tournant|fouettant)\b"
    r"|\bsans\s+(?:cesser|arreter|s\W?arreter)\s+de\s+(?:remuer|melanger|tourner|fouetter)\b"
)
# Ce qu'on surveille sur le feu ou sans appareil ne se fait pas sans toi ; au four, on jette un œil.
_WATCHED: Final = re.compile(r"\ben\s+surveillant\b|\bsurveille[rz]\b")
_UNATTENDED_APPLIANCES: Final = frozenset(
    {"four", "air_fryer", "micro_ondes", "autocuiseur", "robot_cuiseur"}
)
# « Lorsque le rôti est cuit » dit quand vient le geste, pas une cuisson : le participe qui suit un état ne se
# lit pas comme un verbe.
_STATE: Final = re.compile(
    r"\b(?:est|sont|soit|soient|sera|seront|etre|une\s+fois)\s+(?:bien\s+|tres\s+|presque\s+)?\w+"
)
# Après un article, « tranche » ou « mélange » est un nom ; « les trancher » reste un geste.
_DETERMINER: Final = re.compile(
    r"\b(?:le|la|les|l|un|une|des|de|du|d|en|au|aux|ce|ces|cette|sa|ses|son|leurs?|chaque|quelques"
    r"|fines?|grosses?|petites?|belles?|epaisses?)\W*$"
)
_WORD: Final = re.compile(r"\w+")
# « Une fois la feta dorée et les figues cuites, sortez-les » : la proposition dit quand vient le geste.
_ONCE_DONE: Final = re.compile(r"(?:^|(?<=[.;:!?]))\W*une\s+fois\s+[^.,;:!?]*")
# « jusqu'à ce que le mélange blanchisse » dit quand s'arrêter, « afin de mélanger le gelé » à quoi sert le
# geste : ce qui les suit n'est pas un geste de plus.
_TARGET_STATE: Final = re.compile(r"\b(?:jusqu\W*a\s+ce\s+qu|afin\s+(?:de|d|qu))\b[^.,;:!?]*")
# « Juste avant de servir, coupez la salade » dit quand vient le geste : le verbe qui suit « avant de » ne
# l'est pas.
_LATER: Final = re.compile(rf"{_BEFORE}\w+")
# « Réfrigérer à cette étape, si désiré » laisse le geste au choix : il n'est pas de l'étape. Le choix ne
# porte que sur sa proposition : « réfrigérer 2 heures ou congeler à cette étape, si désiré » réfrigère.
_AT_WILL: Final = (
    r"\b(?:si\s+(?:desiree?s?|souhaitee?s?|vous\s+le\s+(?:desirez|souhaitez|voulez))|facultatif)\b"
)
_OPTIONAL: Final = re.compile(
    rf"{_AT_WILL}\s*,[^.;:!?,]*|\b(?:(?!\b(?:ou|et|puis)\b)[^.;:!?,])*,?\s*{_AT_WILL}"
)
# « Sortez le beurre du réfrigérateur » dit d'où il vient : rien n'y va au froid.
_OUT_OF_THE_COLD: Final = re.compile(r"\b(?:du|hors\s+du)\s+(?:frigo|refrigerateur|congelateur)\b")
# « Sortez le flan du four » le libère : l'étape ne le prend pas ; « la température du four » le garde.
_OUT_OF_THE_OVEN: Final = re.compile(r"(?<!temperature\s)\b(?:du|hors\s+du)\s+four\b")
# De même « sortez-la du air fryer », où l'air fryer n'est pas non plus le geste du référentiel ; « le panier
# du air-fryer » le garde.
_TAKEN_OUT_OF_AN_APPLIANCE: Final = re.compile(
    r"\b(?:sort|retir)\w*[^.;:!?]*?(?P<appliance>\b(?:du|de\s+la|de\s+l\W?)\s*"
    r"(?:air[-\s]?fry(?:er|euse)|micro[-\s]?ondes?|autocuiseur|cookeo|robot\s+cuiseur)\b)"
)
# « Un plat allant au four » dit le plat, pas l'appareil du geste : on le remplit avant de l'enfourner.
_OVENPROOF: Final = re.compile(r"\ballant\s+au\s+four\b")
# « Le couvercle d'une cocotte » sert de gabarit : la cocotte n'est pas sur le feu.
_LID: Final = re.compile(r"\bcouvercle\s+(?:de\s+la|du|d\W?\s*une?)\s+\w+")
# « Faites fondre sur feu doux ou au micro-ondes » : l'autre choix n'est pas l'ustensile du geste.
_OTHER_CHOICE: Final = re.compile(r"\bou\s+(?:au|aux|a|dans|en|sur)\b[^.;:!?,]*")
# « Si vous n'avez pas de micro-ondes » dit l'appareil qui manque, pas celui du geste.
_MISSING_APPLIANCE: Final = re.compile(
    r"\b(?:si\s+(?:vous\s+n\W?\s*avez|tu\s+n\W?\s*as)\s+pas|a\s+defaut|faute)\s+(?:de|du|des|d\W)[^.;:!?,]*"
)
# Des oignons qui fondent se remuent, à la différence du beurre ou du chocolat.
_MELTING: Final = "faire fondre"
_SWEATED: Final = re.compile(r"\b(?:oignons?|echalotes?|ail|poireaux?|legumes?)\b")
# Ce qu'on ajoute dans la poêle ou le wok qui chauffent y cuit en remuant ; ajouter le sel reste un geste.
_ADDED: Final = re.compile(r"\b(?:r?ajout|y\s+(?:mettre|mettez|verser|versez|jeter|jetez))")
# L'appareil d'un geste qui ne chauffe pas (blender, batteur) cède à une attente écrite dans l'étape.
_HEATING_APPLIANCES: Final = frozenset({"plaques", *_UNATTENDED_APPLIANCES})
# « Cuire 45 min » dans un four préchauffé y cuit, sauf ce qui cuit dans l'eau ou à feu doux.
_ON_THE_HOB: Final = re.compile(
    r"\b(?:eau|bouill|ebullition|vapeur|pates\b|riz\b|semoule|pommes?\s+de\s+terre|poch|feu\b)"
)
# Sans durée écrite, un geste de main mené « jusqu'à ébullition », ou remué « sur feu doux » (« versez le
# fromage sans cesser de remuer sur feu doux »), cuit sur le feu, et s'y surveille s'il est remué ; le beurre
# posé « dans une poêle sur feu vif » n'est que posé.
_UNTIL_BOILING: Final = re.compile(r"\bjusqu\W*a\s+(?:l\W?\s*)?ebullition\b")
# « Ajouter petit à petit le bouillon jusqu'à ce que le riz ait tout absorbé » : un risotto, qui cuit sur le
# feu et se surveille ; la semoule qui gonfle hors du feu ne s'ajoute pas.
_UNTIL_ABSORBED: Final = re.compile(
    r"\bjusqu\W*a\s+(?:ce\s+qu[^.;:!?]*\babsorbe|(?:complete\s+|totale\s+)?absorption)\b"
)
# « Arrêter la cuisson lorsque les pommes de terre sont tendres » attend l'état visé : c'est la cuisson sur le
# feu, quand l'étape qui l'a lancée n'en écrit pas la durée.
_STOPPED_WHEN_DONE: Final = re.compile(
    r"^\W*arret\w*\s+(?:la\s+cuisson|le\s+feu)\b.*\b(?:lorsqu|quand|des\s+qu|une\s+fois\s+qu)"
)
_HEAT_SETTING: Final = re.compile(r"\b(?:a|sur)\s+(?:un\s+)?feu\s+(?:tres\s+)?(?:doux|moyen|vif|fort)\b")
_BOILING_VERB: Final = "porter à ébullition"
# « Laissez à température ambiante. » attend sans verbe ni durée : un repos, que la cuisine puisse compter.
_RESTING_VERB: Final = "laisser reposer"
_STIRRING: Final = re.compile(r"(?:melang|remu|fouett|batt|tourn)")
# « Sans les éplucher, coupez » ou « découvrez (ou sortez du sac) » : ce geste-là ne se fait pas.
_NOT_DONE: Final = re.compile(r"\b(?:sans|ou)\W+(?:(?:les?|la|l|en|y|se|s)\W+)*$")
# « - sauce bolognaise » : une puce sans geste ni durée liste ce qui accompagne ; « - Former un puits »,
# d'un verbe que le référentiel ne connaît pas, reste un geste. La puce : un trait, un tiret, un point ou un
# astérisque.
_LIST_ITEM: Final = re.compile(r"^\W*?[-\u2013\u2014\u2022*\u00b7]\s*(?P<first>\w+)")


@dataclass(frozen=True, slots=True)
class DurationRow:
    """Une ligne de `default_duration`."""

    verb: str
    appliance_type: str | None
    base_minutes: Decimal
    nature: StepNature
    scales_with_weight: bool  # `lineaire_plafonne` : la durée suit les grammes cités, jusqu'au triple


@dataclass(frozen=True, slots=True)
class ReadStep:
    is_action: bool
    verb: str | None  # celui du référentiel
    appliance: str | None  # un code de `appliance_catalog`
    minutes: Decimal | None
    time_origin: TimeOrigin | None  # `written` ou `estimated`, avec une durée seulement
    temperature_c: int | None  # écrite
    nature: StepNature | None
    # Une étape sans toi : les gestes écrits avant son attente (« coupez…, enfournez 40 min »), qui ne sont
    # pas dans `minutes`. Nul sans autre geste, et pour une étape aux mains ou à surveiller.
    hands_minutes: Decimal | None


_NOT_AN_ACTION: Final = ReadStep(False, None, None, None, None, None, None, None)


@dataclass(frozen=True, slots=True)
class _Verb:
    canonical: str
    pattern: re.Pattern[str]
    uses_appliance: bool
    noun_forms: frozenset[str]  # celles d'un verbe en -er qu'un nom partage (« tranche », « tranches »)

    def gestures(self, text: str) -> Iterator[re.Match[str]]:
        """Les endroits où le verbe se lit comme un geste, pas comme le nom qui porte son radical."""
        for match in self.pattern.finditer(text):
            word = _WORD.match(text, match.start())
            if (
                word is None
                or word[0] not in self.noun_forms
                or not _DETERMINER.search(text, 0, match.start())
            ):
                yield match

    def gesture(self, text: str) -> re.Match[str] | None:
        return next(self.gestures(text), None)


@dataclass(frozen=True, slots=True)
class _Heads:
    text: str  # l'étape repliée, où les positions valent
    found: dict[_Verb, re.Match[str]]
    positions: dict[_Verb, int]  # là où le verbe se lit en tête de proposition


@dataclass(frozen=True, slots=True)
class _Preheating:
    appliance: str
    temperature_c: int | None


@dataclass(frozen=True, slots=True)
class _Stretch:
    """Un morceau de l'étape, du geste ou de l'attente qui l'ouvre jusqu'au suivant."""

    verb: _Verb | None  # le geste qui l'ouvre ; nul pour une attente, ou le début de l'étape
    minutes: Decimal | None  # écrites
    waited: bool  # ses minutes écrites sont une attente
    # Ses minutes écrites t'occupent : son geste ne cuit pas sans toi (« laissez réduire 2 minutes »), ou,
    # d'un verbe que le référentiel ne connaît pas, il est sur le feu (« à feu moyen, attendrir 3 minutes »).
    busy: bool


class StepReader:
    """Le référentiel des durées, indexé une fois : un verbe composé ou plus long passe avant (« cuire sous
    pression » avant « cuire »)."""

    def __init__(
        self, durations: Sequence[DurationRow], aliases: Mapping[str, str], non_actions: Iterable[str]
    ) -> None:
        self._durations = tuple(durations)
        self._aliases = dict(aliases)
        # Sans minuscules : `\S` deviendrait `\s` ; la casse, l'option la porte.
        self._non_actions = tuple(re.compile(_unaccented(pattern), re.IGNORECASE) for pattern in non_actions)
        with_appliance = {row.verb for row in self._durations if row.appliance_type is not None}
        heating = {
            row.verb
            for row in self._durations
            if _catalogue_appliance(row.appliance_type) in _HEATING_APPLIANCES
        }
        self._appliance_verbs = frozenset(with_appliance)
        # Les gestes de main, comme `gestesMin` (`worker/src/etape.ts`) : sans appareil, et pas une attente.
        self._hand_rows: dict[str, DurationRow] = {}
        for row in self._durations:
            if row.appliance_type is None and row.nature is not StepNature.ALONE:
                self._hand_rows.setdefault(row.verb, row)
        self._cold_appliance_verbs = frozenset(with_appliance - heating)
        self._cooking_alone_verbs = frozenset(
            row.verb for row in self._durations if row.nature is StepNature.ALONE and row.verb in heating
        )
        self._waiting_verbs = frozenset(
            row.verb
            for row in self._durations
            if row.nature is StepNature.ALONE and row.appliance_type is None
        )
        verbs = dict.fromkeys([*(row.verb for row in self._durations), *self._aliases])
        self._verbs = tuple(
            _Verb(
                canonical=(canonical := self._aliases.get(verb, verb)),
                pattern=_verb_pattern(verb),
                uses_appliance=canonical in with_appliance,
                noun_forms=_noun_forms(verb),
            )
            for verb in sorted(verbs, key=lambda verb: -len(_fold(verb)))
        )

    def read(self, text: str, pieces: int | None = None) -> ReadStep:
        """L'étape lue seule. `pieces` : ce que fait la recette, pour une durée écrite par crêpe ; sans lui,
        elle en vaut une."""
        return self._read(
            text,
            pieces,
            heated=None,
            on_the_heat=False,
            cooking_unweighed=False,
            baked_after=False,
            unwritten_wait=None,
            served_later=False,
        )

    def read_in_order(self, texts: Sequence[str], pieces: int | None = None) -> tuple[ReadStep, ...]:
        """Les étapes d'une recette, chacune lue après celles qui la précèdent. « Cuire » sans ustensile
        écrit, dans l'appareil qu'une étape a préchauffé et qu'aucune n'a encore pris, est enfourner
        (« Préchauffer le four… », puis « Cuire 45 min. ») ; « enfourner » sans durée, quand l'étape
        suivante écrit la cuisson, laisse son étape à ses autres gestes (« Remplir les moules. Enfourner. »,
        puis « Faire cuire 12 minutes ») : la cuisson ne se compte qu'une fois. Les heures qui précèdent le
        service, quand une étape suivante écrit cette attente (« 6 heures avant de servir, démoulez », puis
        « réservez au frais 6 heures »), ne se comptent qu'une fois aussi. La température d'un préchauffage
        dit en passant va à l'étape qui occupe l'appareil. Un geste que le référentiel fait au micro-ondes
        (« réchauffer »), sans appareil écrit, juste après une étape sur le feu, se fait dans ce qui chauffe
        déjà (« … à feu doux », puis « ajouter les haricots et réchauffer »). Arrêter la cuisson à l'état
        visé (« lorsque les pommes de terre sont tendres »), après une cuisson sur le feu sans durée écrite,
        est cette cuisson, comptée une fois."""
        alone = [self.read(text, pieces) for text in texts]
        steps: list[ReadStep] = []
        heated: str | None = None
        heated_to: int | None = None
        on_the_heat = False
        cooking_unweighed = False  # la dernière cuisson, sur le feu, n'écrit pas sa durée
        written: set[Decimal] = set()
        for index, text in enumerate(texts):
            later = alone[index + 1 :]
            baked_after = (
                bool(later)
                and later[0].time_origin is TimeOrigin.WRITTEN
                and later[0].verb in {_COOKING_VERB, _BAKING_VERB}
            )
            folded = _fold(text.strip())
            serving_wait = _serving_wait(folded)
            served_later = serving_wait is not None and any(
                step.nature is StepNature.ALONE
                and step.time_origin is TimeOrigin.WRITTEN
                and step.minutes == serving_wait
                for step in later
            )
            opening_wait = _opening_wait(folded)
            unwritten_wait = (
                opening_wait
                if steps and steps[-1].time_origin is not TimeOrigin.WRITTEN and opening_wait not in written
                else None
            )
            written.update(_minutes(match) for match in _DURATION.finditer(folded))
            step = self._read(
                text,
                pieces,
                heated=heated,
                on_the_heat=on_the_heat,
                cooking_unweighed=cooking_unweighed,
                baked_after=baked_after,
                unwritten_wait=unwritten_wait,
                served_later=served_later,
            )
            if step.verb == _PREHEATING_VERB:
                heated, heated_to = step.appliance, step.temperature_c
            elif (preheating := self._preheating(text)) is not None:
                taken = step.verb in self._appliance_verbs and step.appliance == preheating.appliance
                heated = None if taken else preheating.appliance
                heated_to = None if taken else preheating.temperature_c
            elif step.appliance == heated:
                if step.temperature_c is None and heated_to is not None:
                    step = replace(step, temperature_c=heated_to)
                heated, heated_to = None, None
            if step.is_action:
                on_the_heat = step.appliance == _ON_THE_HEAT
            if step.appliance in _HEATING_APPLIANCES:
                cooking_unweighed = (
                    on_the_heat
                    and step.time_origin is not TimeOrigin.WRITTEN
                    and _STOPPED_WHEN_DONE.search(folded) is None
                )
            steps.append(step)
        return tuple(steps)

    def _read(
        self,
        text: str,
        pieces: int | None,
        *,
        heated: str | None,
        on_the_heat: bool,
        cooking_unweighed: bool,
        baked_after: bool,
        unwritten_wait: Decimal | None,
        served_later: bool,
    ) -> ReadStep:
        """`heated` : l'appareil préchauffé que rien n'a pris depuis ; `on_the_heat` : l'étape d'avant est sur
        le feu ; `cooking_unweighed` : la dernière cuisson est sur le feu, sans durée écrite ; `baked_after` :
        l'étape suivante écrit la cuisson ; `unwritten_wait` : l'attente qui ouvre l'étape, qu'aucune autre
        n'a écrite ; `served_later` : une étape suivante écrit les heures qui précèdent le service."""
        if self.says_no_gesture(text):
            return _NOT_AN_ACTION
        folded = _blank(_OPTIONAL, _fold(text.strip()))
        if served_later:
            folded = _blank(_BEFORE_SERVING, folded)
        gestures = _blank(_MEANWHILE, folded)
        heads = self._heads(gestures)
        waiting = _is_waiting(_blank(_ASIDE, gestures))
        written_minutes = _written_minutes(folded, pieces)
        if unwritten_wait is not None:
            written_minutes = (written_minutes or Decimal(0)) + unwritten_wait
        weighed = written_minutes is not None
        stretches = self._stretches(gestures, heads, pieces)
        waits_most = weighed and self._waits_most(stretches, unwritten_wait or Decimal(0))
        verb, clause = self._verb(
            heads, waits_most if weighed else waiting, weighed, baked_after and not weighed
        ) or (None, "")
        if verb is None and _IN_THE_OVEN.search(folded):
            verb = _BAKING_VERB
        written_appliance = _gesture_appliance(heads, folded, verb)
        if verb == _COOKING_VERB and written_appliance is None and not _ON_THE_HOB.search(folded):
            if heated is not None:
                verb, written_appliance = _BAKING_VERB, heated
            elif _bakes(folded) and not self._cooks_in(verb, _OVEN):
                verb, written_appliance = _BAKING_VERB, _OVEN
        if (
            written_appliance is None
            and on_the_heat
            and (default := self._row(verb, None)) is not None
            and default.appliance_type == _MICROWAVE
        ):
            written_appliance = _ON_THE_HEAT
        row = self._row(verb, written_appliance)
        boiled = _UNTIL_BOILING.search(folded) is not None
        absorbed = _UNTIL_ABSORBED.search(folded) is not None and _ADDED.search(folded) is not None
        stirred = (
            _is_stirred(folded) or absorbed or (verb is not None and _STIRRING.match(_fold(verb)) is not None)
        )
        heat_cooks = (
            written_minutes is None
            and _is_a_hand_gesture(row)
            and (boiled or absorbed or (stirred and _HEAT_SETTING.search(folded) is not None))
        )
        if heat_cooks:
            verb = _BOILING_VERB if boiled else _COOKING_VERB
            written_appliance = _ON_THE_HEAT
            row = self._row(verb, written_appliance)
        if verb is None and written_minutes is None and waiting:
            verb = _RESTING_VERB
            row = self._row(verb, None)
        stopped = cooking_unweighed and _STOPPED_WHEN_DONE.search(folded) is not None
        if verb is None and written_minutes is None and stopped:
            verb, written_appliance = _COOKING_VERB, _ON_THE_HEAT
            row = self._row(verb, written_appliance)
        if verb is None and written_minutes is None:
            return ReadStep(False, None, None, None, None, _written_temperature(folded), None, None)
        if written_minutes is not None:
            minutes, origin = written_minutes, TimeOrigin.WRITTEN
        elif row is not None:
            minutes, origin = _default_minutes(row, _written_grams(folded)), TimeOrigin.ESTIMATED
        else:
            minutes, origin = None, None
        appliance = written_appliance or _catalogue_appliance(None if row is None else row.appliance_type)
        # Le four préchauffé en passant pour une étape qui vient n'est pas à la température des plaques.
        preheating = self._preheating(text)
        temperature_c = _written_temperature(
            _clauses_blanked(heads, folded, _PREHEATING_VERB)
            if preheating is not None and verb != _PREHEATING_VERB and appliance != preheating.appliance
            else folded
        )
        # Une attente sans durée écrite, hors de la proposition du geste (« étaler…, et mettre le tout au
        # frigo »), ne compte pas : les minutes sont celles du geste, qui reste à toi.
        if waits_most or (written_minutes is None and waiting and _is_waiting(clause)):
            nature = StepNature.ALONE
        elif row is None:
            nature = StepNature.HANDS
        elif (heat_cooks and stirred) or _is_watched(row, appliance, folded):
            nature = StepNature.WATCH
        else:
            nature = row.nature
        if origin is TimeOrigin.ESTIMATED and nature is StepNature.HANDS and row is not None:
            minutes = self._gestures_minutes(heads, row, _written_grams(folded))
        hands_minutes = None
        if nature is StepNature.ALONE and minutes is not None:
            hands, written_hands = self._hands(stretches, _written_grams(folded), waits_most)
            # Sans reste pour l'attente (« pétrissez 10 min et enfournez »), l'étape ne se coupe pas.
            if hands > 0 and minutes > written_hands:
                minutes -= written_hands
                hands_minutes = hands
        return ReadStep(
            is_action=True,
            verb=verb,
            appliance=appliance,
            minutes=minutes,
            time_origin=origin,
            temperature_c=temperature_c,
            nature=nature,
            hands_minutes=hands_minutes,
        )

    def says_no_gesture(self, text: str) -> bool:
        """Rien, ou une phrase qui ne décrit aucun geste (« Bon appétit ! ») : jamais une étape. Un verbe que
        le référentiel ne connaît pas, lui, peut en être une."""
        folded = _fold(text.strip())
        if not folded or any(pattern.search(folded) for pattern in self._non_actions):
            return True
        item = _LIST_ITEM.match(folded)
        return (
            item is not None
            and not _INFINITIVE_OR_IMPERATIVE.search(item["first"])
            and not self._heads(folded).positions
            and _DURATION.search(folded) is None
        )

    def writes_a_duration(self, text: str) -> bool:
        """Le texte écrit une durée, que l'étape la dure ou non (« au bout de 2 h »)."""
        return _DURATION.search(_fold(text)) is not None

    def writes_a_temperature(self, text: str) -> bool:
        """Le texte écrit une température, que l'étape la prenne ou non (« préchauffez le four à 200 °C »)."""
        return _written_temperature(_fold(text)) is not None

    def _heads(self, folded: str) -> _Heads:
        """Les verbes lus comme des gestes, et où chacun se lit en tête de proposition. Les états
        (« lorsque le rôti est cuit »), les buts (« jusqu'à ce qu'il dore »), ce qui vient plus tard (« avant
        de servir »), ce qui sort du froid et l'attente qui ouvre l'étape (« au bout de 2h gratter ») sont
        effacés à longueur égale : les positions valent dans le texte reçu. Un geste qu'on ne fait pas
        (« sans les éplucher ») ou laissé au choix (« ou sortez du sac ») n'est en tête d'aucune
        proposition."""
        if (opening := _opening_wait_match(folded)) is not None:
            folded = " " * opening.end() + folded[opening.end() :]
        text = _blank(_STATE, _blank(_ONCE_DONE, folded))
        text = _taken_out_blanked(_blank(_OUT_OF_THE_COLD, _blank(_LATER, _blank(_TARGET_STATE, text))))
        found = _outermost({verb: match for verb in self._verbs if (match := verb.gesture(text))})
        clause_heads = _clause_heads(text)
        positions = {
            verb: position
            for verb in found
            if (position := _head_position(verb, text, clause_heads)) is not None
            and not _NOT_DONE.search(text, 0, position)
        }
        return _Heads(text, found, positions)

    def _verb(self, heads: _Heads, waiting: bool, weighed: bool, baked_after: bool) -> tuple[str, str] | None:
        """Le geste se lit en tête de proposition : le verbe qui mobilise un appareil (« ajoutez le poulet et
        faites-le dorer » occupe la poêle), puis dans une attente le verbe qui attend (« couvrez…, puis
        laissez reposer »), puis le premier écrit. Faute de verbe en tête, le plus long lu ailleurs. Un
        préchauffage dit en passant laisse le geste aux autres verbes de l'étape ; un plat qu'on sort, au
        geste lu en tête d'une autre proposition. Quand les durées écrites ont pesé l'attente (`weighed`),
        elles tranchent : une étape qui attend laisse le geste au verbe qui attend plutôt qu'à un appareil
        qui ne chauffe pas (« mixer… puis réfrigérer 1 heure ») ; une étape qui n'attend pas le laisse au
        premier geste (« laissez reposer 5 minutes, puis pétrissez 10 minutes »). Une cuisson que l'étape
        suivante écrit (`baked_after`) laisse le geste aux autres verbes de l'étape. Rendu avec la proposition
        où il se lit."""
        at_heads = sorted(heads.positions, key=heads.positions.__getitem__)
        candidates = [
            *(
                verb
                for verb in at_heads
                if verb.uses_appliance
                and not (weighed and waiting and verb.canonical in self._cold_appliance_verbs)
            ),
            *(verb for verb in at_heads if waiting and verb.canonical in self._waiting_verbs),
            *(
                verb
                for verb in at_heads
                if weighed and not waiting and verb.canonical not in self._waiting_verbs
            ),
            *at_heads,
            *heads.found,
        ]
        if baked_after:
            candidates = [verb for verb in candidates if verb.canonical != _BAKING_VERB] or candidates
        chosen = next(iter(candidates), None)
        if chosen is None:
            return None
        if chosen.canonical == _PREHEATING_VERB:
            chosen = next((verb for verb in candidates if verb.canonical != _PREHEATING_VERB), chosen)
        elif chosen.canonical == _TAKING_OUT_VERB:
            chosen = next(
                (verb for verb in at_heads if verb.canonical not in {_TAKING_OUT_VERB, _PREHEATING_VERB}),
                chosen,
            )
        position = heads.positions.get(chosen, heads.found[chosen].start())
        return chosen.canonical, _clause_around(heads.text, position)

    def _preheating(self, text: str) -> _Preheating | None:
        """Le préchauffage écrit dans l'étape : l'appareil de sa proposition, ou du référentiel, et la
        température qu'elle écrit."""
        heads = self._heads(_fold(text.strip()))
        position = next(
            (position for verb, position in heads.positions.items() if verb.canonical == _PREHEATING_VERB),
            None,
        )
        if position is None:
            return None
        clause = _clause_around(heads.text, position)
        row = self._row(_PREHEATING_VERB, None)
        appliance = _written_appliance(clause) or _catalogue_appliance(
            None if row is None else row.appliance_type
        )
        return None if appliance is None else _Preheating(appliance, _written_temperature(clause))

    def _stretches(self, folded: str, heads: _Heads, pieces: int | None) -> list[_Stretch]:
        """L'étape coupée à chaque geste et à chaque attente lus. Chaque durée écrite va au geste ou à
        l'attente lus avant elle. Un verbe attendu (« laissez-le s'égoutter ») est l'attente, pas un geste ;
        un geste qui part au froid (« mettre 1/2 heure au congélateur ») ou au four (« couvrir et cuire au
        four 1 h 30 ») attend aussi, sauf si les mains y restent occupées (« en remuant »)."""
        quiet = _blank(_ASIDE, heads.text)
        waits = [match.span() for pattern in (_WAITING, _WAITING_HEADER) for match in pattern.finditer(quiet)]
        # « avant de servir » est effacé des gestes : l'attente se lit dans le texte reçu.
        waits += [match.span() for match in _BEFORE_SERVING.finditer(_blank(_ASIDE, folded))]
        wait_starts = {start for start, _ in waits} | {
            position for verb, position in heads.positions.items() if verb.canonical in self._waiting_verbs
        }
        gestures = {
            position: verb
            for verb, position in heads.positions.items()
            if verb.canonical not in self._waiting_verbs
            and not any(start <= position < end for start, end in waits)
        }
        starts = sorted(wait_starts | set(gestures) | {0})
        stretches: list[_Stretch] = []
        for start, end in zip(starts, [*starts[1:], len(folded)], strict=True):
            minutes = _written_minutes(folded[start:end], pieces)
            away = _IN_THE_COLD.search(quiet, start, end) or _IN_THE_OVEN.search(quiet, start, end)
            if start in wait_starts:
                waiting_from: int | None = start
            else:
                waiting_from = None if away is None else away.start()
            waited = waiting_from is not None and not _HANDS_STILL_BUSY.search(quiet, waiting_from, end)
            verb = None if start in wait_starts else gestures.get(start)
            # « Laissez cuire… en remuant » : le « laissez » est avant le geste, dans sa proposition.
            stretch = quiet[_clause_span(quiet, start)[0] : end]
            if verb is None:
                busy = _written_appliance(stretch) == _ON_THE_HEAT
            else:
                busy = verb.canonical not in self._cooking_alone_verbs or _is_stirred(stretch)
            stretches.append(_Stretch(verb, minutes, waited, busy))
        return stretches

    @staticmethod
    def _waits_most(stretches: Sequence[_Stretch], waited_before: Decimal) -> bool:
        """L'étape attend quand ses attentes écrites, `waited_before` comprise, durent au moins autant que
        ses gestes."""
        total = waited_before + sum(
            (stretch.minutes for stretch in stretches if stretch.minutes is not None), Decimal(0)
        )
        waited = waited_before + sum(
            (stretch.minutes for stretch in stretches if stretch.minutes is not None and stretch.waited),
            Decimal(0),
        )
        return total > 0 and 2 * waited >= total

    def _hands(
        self, stretches: Sequence[_Stretch], grams: Decimal | None, waits_most: bool
    ) -> tuple[Decimal, Decimal]:
        """Les minutes des gestes de main d'une étape sans toi, et celles d'entre elles qui sont écrites : la
        durée écrite d'un geste qui n'attend pas, sinon celle du référentiel, une fois par verbe. Quand ses
        attentes écrites font l'étape (`waits_most`), toute durée écrite qui n'attend pas et t'occupe est à
        tes mains (« à feu moyen, attendrir 3 minutes…, cuire 1 minute en remuant…, cuire au four 1 h »)."""
        hands = written = Decimal(0)
        counted: set[str] = set()
        for stretch in stretches:
            row = None if stretch.verb is None else self._hand_rows.get(stretch.verb.canonical)
            yours = row is not None or (waits_most and stretch.busy)
            if stretch.minutes is not None and not stretch.waited and yours:
                hands += stretch.minutes
                written += stretch.minutes
            elif row is not None and row.verb not in counted:
                hands += _default_minutes(row, grams)
            if row is not None:
                counted.add(row.verb)
        return hands, written

    def _gestures_minutes(self, heads: _Heads, row: DurationRow, grams: Decimal | None) -> Decimal:
        """Une étape aux mains dure son geste et chaque geste de main lu en tête de proposition, une fois par
        verbe : « laver, éplucher… et les couper » en compte trois."""
        rows = {row.verb: row}
        for verb in heads.positions:
            if (hand := self._hand_rows.get(verb.canonical)) is not None:
                rows.setdefault(hand.verb, hand)
        return sum((_default_minutes(each, grams) for each in rows.values()), Decimal(0))

    def _cooks_in(self, verb: str, appliance: str) -> bool:
        """Le référentiel fait déjà cuire ce verbe dans cet appareil (« enfourner », alias de « cuire »)."""
        row = self._row(verb, None)
        return row is not None and _catalogue_appliance(row.appliance_type) == appliance

    def _row(self, verb: str | None, written_appliance: str | None) -> DurationRow | None:
        """Ce qui est écrit prime sur ce que le référentiel suppose : l'appareil écrit choisit la ligne."""
        rows = [row for row in self._durations if row.verb == verb]
        if written_appliance is not None:
            for row in rows:
                if _catalogue_appliance(row.appliance_type) == written_appliance:
                    return row
        return next((row for row in rows if row.appliance_type is None), rows[0] if rows else None)


def opens_meanwhile(text: str) -> bool:
    """« Pendant ce temps, coupez les tomates. » : l'étape se fait pendant celle d'avant. Dit plus loin dans
    l'étape (« Faites cuire le riz ; pendant ce temps, … »), il ne parle que de l'étape elle-même."""
    return _OPENING_MEANWHILE.match(_fold(text)) is not None


def _gesture_appliance(heads: _Heads, folded: str, verb: str | None) -> str | None:
    """L'appareil écrit pour le geste : ni l'autre choix (« sur feu doux ou au micro-ondes »), ni celui d'où
    l'on sort un plat (« sortez les brioches du air-fryer »), ni celui que le plat supporte (« un plat allant
    au four »). Un préchauffage dit en passant chauffe le sien pour une étape qui vient : il ne le donne au
    geste que si l'étape n'en écrit pas d'autre (« Préchauffez le four. Faites fondre le beurre sur feu
    doux » : les plaques) et ne cuit pas dans l'eau (« Préchauffez le four. Portez le bouillon à
    ébullition » : l'appareil du référentiel)."""
    written = _blank(
        _OTHER_CHOICE,
        _blank(
            _OVENPROOF,
            _blank(
                _LID,
                _blank(
                    _OUT_OF_THE_OVEN, _taken_out_blanked(_clauses_blanked(heads, folded, _TAKING_OUT_VERB))
                ),
            ),
        ),
    )
    if verb != _PREHEATING_VERB:
        gesture = _clauses_blanked(heads, written, _PREHEATING_VERB)
        if appliance := _written_appliance(gesture):
            return appliance
        if _ON_THE_HOB.search(gesture):
            return None
    return _written_appliance(written)


def _clauses_blanked(heads: _Heads, folded: str, canonical: str) -> str:
    """Les propositions que ce verbe ouvre, effacées à longueur égale."""
    for verb, position in heads.positions.items():
        if verb.canonical == canonical:
            start, end = _clause_span(heads.text, position)
            folded = folded[:start] + " " * (end - start) + folded[end:]
    return folded


def _written_appliance(folded: str) -> str | None:
    present = _blank(_MISSING_APPLIANCE, folded)
    return next((appliance for pattern, appliance in _WRITTEN_APPLIANCES if pattern.search(present)), None)


def _taken_out_blanked(folded: str) -> str:
    """L'appareil d'où l'on sort un plat effacé, le verbe gardé."""
    for match in _TAKEN_OUT_OF_AN_APPLIANCE.finditer(folded):
        start, end = match.span("appliance")
        folded = folded[:start] + " " * (end - start) + folded[end:]
    return folded


def _blank(pattern: re.Pattern[str], text: str) -> str:
    """Le motif effacé par des espaces : le texte garde sa longueur, et ses positions."""
    return pattern.sub(lambda match: " " * len(match[0]), text)


def _outermost(matches: Mapping[_Verb, re.Match[str]]) -> dict[_Verb, re.Match[str]]:
    """« dorer à l'œuf » se lit badigeonner, pas dorer : de deux verbes lus au même endroit, le plus long est
    le geste (« faire tremper les cookies dans le sirop » est imbiber). L'ordre reçu est gardé."""
    return {
        verb: match
        for verb, match in matches.items()
        if not any(
            other.start() < match.end()
            and match.start() < other.end()
            and other.end() - other.start() > match.end() - match.start()
            for other in matches.values()
        )
    }


def _clause_heads(text: str) -> list[tuple[int, int]]:
    """Le début et la fin des premiers mots de chaque proposition."""
    heads: list[tuple[int, int]] = []
    start = 0
    for end, next_start in (
        *((boundary.start(), boundary.end()) for boundary in _CLAUSE_BREAK.finditer(text)),
        (len(text), len(text)),
    ):
        words = list(_WORD.finditer(text, start, end))
        if words:
            heads.append((words[0].start(), words[:_HEAD_WORDS][-1].end()))
        start = next_start
    return heads


def _clause_around(text: str, position: int) -> str:
    start, end = _clause_span(text, position)
    return text[start:end]


def _clause_span(text: str, position: int) -> tuple[int, int]:
    starts = [boundary.end() for boundary in _CLAUSE_BREAK.finditer(text, 0, position)]
    end = _CLAUSE_BREAK.search(text, position)
    return (starts[-1] if starts else 0, len(text) if end is None else end.start())


def _head_position(verb: _Verb, text: str, heads: Sequence[tuple[int, int]]) -> int | None:
    """Où le verbe se lit d'abord comme le geste d'une proposition : son premier mot, ou un infinitif ou un
    impératif parmi les premiers."""
    for match in verb.gestures(text):
        word = _WORD.match(text, match.start())
        for first, end in heads:
            if first <= match.start() < end and (
                match.start() == first or (word is not None and _INFINITIVE_OR_IMPERATIVE.search(word[0]))
            ):
                return match.start()
    return None


def _fold(text: str) -> str:
    """Accents et casse retirés : on compare des radicaux, pas des orthographes. « ½ » s'écrit « 1/2 »."""
    folded = _unaccented(text.lower())
    return folded.replace("½", "1/2").replace("¼", "1/4").replace("¾", "3/4")


def _unaccented(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return stripped.replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")


def _stem(verb: str) -> str:
    """On ne conjugue pas, on coupe : « émincer » donne « eminc », qui attrape « émincez » et « émincés ».
    Les verbes en -vrir, -frir et -rvir, et « sortir », ne gardent pas le « i » : « couvrir » se conjugue
    « couvrez », « servir » « servez », « sortir » « sortez »."""
    first = _fold(verb).split()[0]
    if first.endswith("er"):
        return first[:-2]
    return re.sub(r"re$", "", re.sub(r"ir$", "i", re.sub(r"(?<=[vf]r|rv)ir$|(?<=sort)ir$", "", first)))


def _short_forms(stem: str, infinitive: str) -> str:
    """Un radical court ne se préfixe pas, ses formes s'énumèrent, par groupe ; la fin de mot écarte
    « cuillère » pour « cuire » et « service » pour « servir »."""
    if infinitive.endswith("ir") and stem.endswith("i"):
        endings = "r|t|ts|s|e|es|ssez|ssent|ssons|ssant"
    elif infinitive.endswith("ir"):
        endings = "ir|is|it|e|es|ez|ons|ent|ant"
    elif infinitive.endswith("re"):
        endings = "re|res|t|te|tes|ts|sez|sent|sons|sant|s|ez|e|es"
    else:
        endings = "er|ez|e|es|ee|ees|ant|ons"
    return rf"{re.escape(stem)}(?:{endings})\b"


def _singular(stem: str, infinitive: str) -> str:
    """Un verbe en -ttre perd un « t » au singulier : « mets », « bats ». Rendu en alternative du motif, vide
    pour les autres verbes."""
    return rf"|{re.escape(stem[:-1])}s\b" if infinitive.endswith("ttre") else ""


def _noun_forms(verb: str) -> frozenset[str]:
    first = _fold(verb).split()[0]
    if not first.endswith("er"):
        return frozenset()
    return frozenset({first[:-1], f"{first[:-1]}s"})


def _verb_pattern(verb: str) -> re.Pattern[str]:
    """« faire revenir » : le premier mot se conjugue, les suivants suivent à deux mots au plus."""
    words = _fold(verb).split()
    stem = _stem(verb)
    singular = _singular(stem, words[0])
    if len(words) == 1:
        if len(stem) < _SHORT_STEM:
            return re.compile(rf"\b(?:{_short_forms(stem, words[0])}{singular})")
        # Un verbe en -er ne s'écrit jamais réduit à son radical : « gratin » est le plat, pas « gratiner ».
        # Un verbe en -re qui l'est parle à la 3e personne (« le fond qui vous attend ») : pas le geste. Il ne
        # se conjugue pas non plus en -rir : « attendrir les oignons » n'est pas attendre.
        ending = r"\w" if words[0].endswith("er") else r"(?!ri)\w" if words[0].endswith("re") else ""
        return re.compile(rf"\b(?:{re.escape(stem)}{ending}{singular})")
    # « dorer à l'œuf » s'écrit avec l'une ou l'autre apostrophe.
    rest = r"\S*\s+".join(re.escape(re.sub(r"er$", "", word)).replace("'", "['’]") for word in words[1:])
    return re.compile(rf"\b(?:{re.escape(stem)}{singular})\S*\s+(?:\w+\s+){{0,2}}{rest}")


def _written_minutes(folded: str, pieces: int | None) -> Decimal | None:
    """« 1 h 30 », « 10 à 15 minutes » (le milieu), « 25 min », « une demi-heure », « une nuit » : leur somme,
    ou la durée d'une crêpe autant de fois que la recette en fait. Une durée par face compte les deux ; une
    durée conseillée (« au mieux une nuit ») seulement s'il n'y en a pas d'autre."""
    lengths: list[Decimal] = []
    advised: list[Decimal] = []
    for start, end, minutes in _durations(folded):
        if (
            _NOT_THE_STEP_LENGTH_BEFORE.search(folded, 0, start)
            or _NOT_THE_STEP_LENGTH_AFTER.match(folded, end)
            or _PER_WEIGHT.match(folded, end)
        ):
            continue
        if each_face := _EACH_FACE.match(folded, end):
            minutes, end = 2 * minutes, each_face.end()
        if _PER_PIECE.match(folded, end):
            return minutes * (pieces or 1)
        (advised if _ADVISED_BEFORE.search(folded, 0, start) else lengths).append(minutes)
    chosen = lengths or advised
    return sum(chosen, Decimal(0)) if chosen else None


def _durations(folded: str) -> Iterator[tuple[int, int, Decimal]]:
    """Chaque durée écrite, où elle commence et finit ; une fourchette en deux unités (« entre 30 min et
    1 h ») en est une, qui vaut son milieu."""
    matches = list(_DURATION.finditer(folded))
    index = 0
    while index < len(matches):
        low = matches[index]
        high = matches[index + 1] if index + 1 < len(matches) else None
        if high is not None and _is_a_span(folded, low, high):
            yield low.start(), high.end(), (_minutes(low) + _minutes(high)) / 2
            index += 2
        else:
            yield low.start(), low.end(), _minutes(low)
            index += 1


def _is_a_span(folded: str, low: re.Match[str], high: re.Match[str]) -> bool:
    between = folded[low.end() : high.start()]
    return _SPAN_JOIN.fullmatch(between) is not None or (
        _BETWEEN_JOIN.fullmatch(between) is not None and _BETWEEN.search(folded, 0, low.start()) is not None
    )


def _is_a_hand_gesture(row: DurationRow | None) -> bool:
    """Aucun verbe connu, ou un geste qui n'occupe aucun appareil et n'attend pas."""
    return row is None or (row.appliance_type is None and row.nature is not StepNature.ALONE)


def _opening_wait(folded: str) -> Decimal | None:
    """L'attente qui ouvre l'étape (« au bout de 2 h, grattez »), s'il y en a une."""
    duration = _opening_wait_match(folded)
    return None if duration is None else _minutes(duration)


def _opening_wait_match(folded: str) -> re.Match[str] | None:
    """La durée de l'attente qui ouvre l'étape : le texte jusqu'à sa fin dit quand vient le geste."""
    opening = _OPENING_WAIT.match(folded)
    return None if opening is None else _DURATION.match(folded, opening.end())


def _serving_wait(folded: str) -> Decimal | None:
    """Les heures qui précèdent le service (« 6 heures avant de servir, démoulez »), s'il y en a."""
    serving = _BEFORE_SERVING.search(_blank(_ASIDE, folded))
    return None if serving is None else _minutes(serving)


def _minutes(match: re.Match[str]) -> Decimal:
    if match["low_hours"] is not None:
        low = int(match["low_hours"]) * 60 + int(match["low_minutes"] or 0)
        high = int(match["high_hours"]) * 60 + int(match["high_minutes"] or 0)
        return Decimal(low + high) / 2
    if match["hours"] is not None:
        return Decimal(int(match["hours"]) * 60 + int(match["and_minutes"]))
    if match["low"] is not None:
        middle = (Decimal(match["low"]) + Decimal(match["high"])) / 2
        return middle * 60 if match["span_unit"].startswith("h") else middle
    if match["numerator"] is not None:
        fraction = Decimal(match["numerator"]) / Decimal(match["denominator"])
        unit = 60 if match["fraction_unit"].startswith("h") else 1
        return (fraction * unit).quantize(_TENTH, ROUND_HALF_UP)
    if match["amount"] is not None:
        amount = Decimal(match["amount"].replace(",", "."))
        if match["unit"].startswith("h"):
            return amount * 60
        if match["unit"].startswith("sec"):
            return max(_UNIT, (amount / 60).quantize(_UNIT, ROUND_HALF_UP))
        return amount
    return next(minutes for name, minutes in _WORDED_MINUTES.items() if match[name] is not None)


def _written_temperature(folded: str) -> int | None:
    """« 180 °C », « 210 degrés », « four 180 », « th. 6 »."""
    if degrees := _DEGREES.search(folded):
        return int(degrees[1] or degrees[2])
    if oven := _OVEN_DEGREES.search(folded):
        return int(oven[1])
    if thermostat := _THERMOSTAT.search(folded):
        return int(thermostat[1]) * _DEGREES_PER_NOTCH
    return None


def _bakes(folded: str) -> bool:
    temperature = _written_temperature(folded)
    return (
        temperature is not None
        and temperature >= _OVEN_MINIMUM_CELSIUS
        and _NOT_AN_OVEN_HEAT.search(folded) is None
    )


def _written_grams(folded: str) -> Decimal | None:
    amounts = [
        Decimal(match[1].replace(",", ".")) * (1000 if match[2].startswith("k") else 1)
        for match in _GRAMS.finditer(folded)
    ]
    return sum(amounts, Decimal(0)) if amounts else None


def _default_minutes(row: DurationRow, grams: Decimal | None) -> Decimal:
    factor = _UNIT
    if row.scales_with_weight and grams:
        factor = min(_MAXIMUM_FACTOR, max(_UNIT, grams / _GRAMS_PER_STEP))
    return (row.base_minutes * factor).quantize(_TENTH, ROUND_HALF_UP)


def _catalogue_appliance(appliance_type: str | None) -> str | None:
    return None if appliance_type is None else _CATALOGUE_APPLIANCES.get(appliance_type, appliance_type)


def _is_waiting(folded: str) -> bool:
    starts = [
        match.start()
        for pattern in (_WAITING, _WAITING_HEADER, _IN_THE_COLD)
        if (match := pattern.search(folded))
    ]
    return bool(starts) and not _HANDS_STILL_BUSY.search(folded, min(starts))


def _is_watched(row: DurationRow, appliance: str | None, folded: str) -> bool:
    if row.nature is StepNature.ALONE and appliance not in _UNATTENDED_APPLIANCES and _WATCHED.search(folded):
        return True
    if appliance != _ON_THE_HEAT:
        return False
    if (
        (row.verb == _MELTING and _SWEATED.search(folded))
        or (row.nature is StepNature.ALONE and _PAN.search(folded) and _ADDED.search(folded))
        or _FLIPPED.search(folded)
        or _is_stirred(folded)
    ):
        return True
    return row.verb == _COOKING_VERB and _PAN.search(folded) is not None


def _is_stirred(folded: str) -> bool:
    return bool(
        _STIRRED_THROUGHOUT.search(folded) or (_STIRRED.search(folded) and not _LEFT_TO_COOK.search(folded))
    )
