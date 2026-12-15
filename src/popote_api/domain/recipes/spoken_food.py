"""Le nom d'un aliment dans une phrase de Popote : « Il te manque la courgette, le tofu fumé et l'huile. »

Le référentiel nomme par une tête suivie de précisions (« Courgette, pulpe et peau, crue ») et ne dit pas le
genre. Le nom court garde la tête, sans ses précisions, ses parenthèses ni ses autres noms (« Lieu jaune ou
colin ») ; l'article vient du premier mot, que la table connaît pour tout le référentiel CIQUAL.
"""

from collections.abc import Mapping
from typing import Final

# L'élision et le h aspiré (« le haricot », « l'huile ») sont écrits mot à mot : aucune règle ne les devine.
_WORDS_BY_ARTICLE: Final = {
    "le ": """
        baba bagel baklava bambou bar basilic beaufort beignet beurre bicarbonate bigorneau biscuit bleu blini
        blé boeuf bonbon boudin bouillon boulgour bretzel brick brie brochet brocoli brownie bulot burger
        bâtonnet cabillaud cacao café cake calmar camembert canard canelé cantal capelan caramel cardon
        carpaccio carrelet carré carvi cassis cassoulet caviar cerf cerfeuil cervelas chabichou champagne
        champignon chaource chapon chausson cheddar cheeseburger cheesecake cheval chevreau chevreuil chevrot
        chewing-gum chili chinchard chocolat chop chorizo chou chou-fleur chou-rave cidre citron clafoutis
        clam clou cocktail coeur coing cola comté concombre confit congre cookie coq corb cordon corned-beef
        cornichon corégone coulirou coulis coulommiers court-bouillon couscous crabe cresson croissant
        croque-madame croque-monsieur crosne crottin croûton crumble cumin curcuma curry céleri céleri-rave
        cône denté dessert diabolo diot double dourian faisan falafel far feijoa fenouil fenugrec feuilleté
        filet flan flocon florentin flétan foie fond fondant fraisier frik fromage fructose fruit fucus germe
        gibier gin gingembre giraumon gombo gorgonzola gouda goûter grana gratin grenadier gressin grondin
        gruyère guacamole gâteau gélifiant gésier hachis haché haddock hamburger hareng haricot hoki homard
        hot-dog houmous jacques jambon jambonneau jus kaki kamanioc ketchup kir kiwi kombu kombucha kouign
        kumquat kéfir lait langres lapin lard lardon laurier lichen lieu lin litchi livarot lièvre liégeois
        lompe longan loup lupin légume macaron mango manioc maquereau maroilles marron marsala mascarpone
        massissi maïs melon merlan merlu mesclun miel mil milk-shake mille-feuille miso mont morbier mouton
        muesli muffin mulet munster museau mélange mérou navarin navet nectar nem neufchâtel nori nougat pain
        palet palmier pamplemousse pan panaché panais panga pangasius pané paprika parmentier parmesan pastis
        pavot pecorino pecten persil petit picodon pied pigeon pignon pilchard piment pissenlit plat poireau
        pois poisson poivre poivron pollen pomelo pont pop-corn porc pot-au-feu potimarron potiron poulet
        pouligny poulpe provolone pruneau pâté pélardon pétillant pétoncle quatre quatre-quarts quinoa radis
        raifort raisin ramboutan reblochon requin rhum ris risotto riz rocamadour rocher rognon romarin rond
        roquefort rouget-barbet rouleau rutabaga rôti sablé sabre safran saindoux saint-félicien
        saint-marcellin saint-nectaire saint-paulin saint-pierre sainte-maure saké salami salers salsifis
        samossa sandre sandwich sang sanglier sarrasin saucisson saumon sauté seigle seitan sel
        selles-sur-cher sirop smoothie snack soja son sorbet sorgho soufflé sprat spéculoos substitut sucre
        sureau surimi sushi sébaste sésame taboulé tacaud tahin tajine tamarin tapioca tarama taro tempeh thon
        thym thé ti tilapia tiramisu tofu tonic topinambour tournesol turbot tzatziki valençay veau vermicelle
        vin vinaigre vivaneau wakamé whisky yakitori yaourt zeste
    """,
    "la ": """
        banane barre base batavia baudroie bette betterave biscotte bière blanquette bogue boisson bonite
        bouchée boulette bresaola brioche brochette brème bûche cacahuète caille cancoillotte canneberge
        cannelle carambole carangue cardamome cardine carotte carpe caïmite cerise cervelle chadèque chair
        chapelure charcuterie charlotte chayote chia chicorée chipolata choucroute chouquette christophine
        châtaigne ciboule cigarette citrouille clémentine compote confiserie confiture coppa coquille
        coriandre corne coupe courge courgette couronne crevette crudité crème crêpe dachine datte dinde
        dorade dragée dulse faisselle farce farine feta feuille ficelle figue flammenkueche fleur focaccia
        fondue fontina fougasse fourme fraise framboise fève fécule galantine galette gaufre gaufrette gelée
        glace gougère goyave gracilaire graine graisse grenade grenouille griotte groseille guimauve gélatine
        génoise harissa julienne khatfa laitue langouste langoustine langue lentille levure limande
        limande-sole limonade lingue liqueur lotte luzerne lécithine macédoine madeleine mandarine mangue
        marjolaine marmelade matière mayonnaise meloukhia menthe merguez meringue mimolette mirabelle
        mortadelle morue moule moussaka mousse moutarde mozzarella myrtille mâche mélasse mûre nectarine
        noisette noix palette pancetta panna papaye pastilla pastèque patate paupiette paëlla perche pintade
        piperade pissaladière pistache pizza poire poitrine polenta pomme potée poudre poule poêlée
        printanière profiterole protéine prune préparation purée pâte pâtisserie pêche quenelle quiche
        raclette raie rascasse ratatouille rhubarbe ricotta riste roquette rosette roulade roussette salade
        salicorne sangria sardine sarriette sauce saucisse sauge saupe scarole seiche semoule sole soupe
        spiruline spécialité tapenade tarte tartiflette tartine terrine tielle tisane tomate tome tomme
        tortilla tourte truite tétragone vanille viande viennoiserie vodka volaille
    """,
    "l'": """
        abat abondance abricot accra agar agneau ail alcool aligot amande amarante amidon ananas anchois
        andouille andouillette aneth anguille anone ao-nori apéritif arachide araignée artichaut ascophylle
        asiago asperge aubergine autruche avocat avoine eau edam emmental empereur endive entremets epice
        escalope escargot espadon estragon esturgeon huile huître igname ile oeuf oie oignon olive omble
        omelette orange oreille orge origan ormeau orphie oseille ossau-iraty osso échalote éclair écrevisse
        édulcorant églefin épaule épeautre éperlan épinard époisses
    """,
    "des ": """
        barres bonbons bouchées boules boulettes brèdes burritos cacahuètes calissons carottes champignons
        chips crackers croûtons cucurbitacées câpres céréales dés fajitas flocons frites fruits gnocchi grains
        haricots herbes joëls lasagnes légumes moules multi-céréales nouilles nuggets oeufs olives petits
        potatoes profiteroles ravioli raviolis rillettes rostis toasts tripes vermicelles épinards pâtes
        pétales
    """,
}

_ARTICLES: Final[Mapping[str, str]] = {
    word: article for article, words in _WORDS_BY_ARTICLE.items() for word in words.split()
}


def spoken_name(name: str) -> str:
    """Le nom court d'un aliment avec son article (« la courgette ») ; sans article si son premier mot n'est
    pas dans la table (un aliment d'Open Food Facts, une marque)."""
    short = name.split(",", 1)[0].split(" (", 1)[0].split(" ou ", 1)[0].strip() or name.strip()
    head = short.split(" ", 1)[0]
    if head[1:] == head[1:].lower():
        short = short[:1].lower() + short[1:]
    article = _ARTICLES.get(head.lower())
    return short if article is None else f"{article}{short}"
