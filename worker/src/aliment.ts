/**
 * Rattachement d'un nom d'ingrédient de recette à un aliment CIQUAL.
 *
 * Le problème : une recette écrit « farine », CIQUAL écrit « Farine de blé tendre
 * ou froment T55 (pour pains) ». Il n'y a pas de correspondance exacte, seulement
 * une meilleure correspondance — et il faut savoir dire « je ne sais pas » plutôt
 * que de rattacher au hasard, sinon les macros sont fausses sans prévenir.
 */

import type { Etat } from './ingredient.ts'

export interface Correspondance {
  foodId: string
  nom: string
  /** 0 à 1. En dessous du seuil, on ne rattache pas : la ligne part en relecture. */
  score: number
}

const ACCENTS = /[̀-ͯ]/g
/**
 * ⚠️ NFD ne décompose PAS les ligatures : « Œuf » restait « uf » après filtrage,
 * ce qui faisait échouer l'ingrédient le plus courant des recettes. Elles se
 * remplacent à la main, avant la normalisation.
 */
const LIGATURES: Array<[RegExp, string]> = [
  [/[\u0153\u0152]/g, 'oe'], [/[\u00e6\u00c6]/g, 'ae'], [/\u00df/g, 'ss'],
]

export const pliure = (s: string) => {
  let t = s
  for (const [re, par] of LIGATURES) t = t.replace(re, par)
  return t.normalize('NFD').replace(ACCENTS, '').toLowerCase()
          .replace(/[^a-z0-9 ]/g, ' ').replace(/\s+/g, ' ').trim()
}

/** Mots qui ne discriminent rien et faussent le score s'ils sont comptés. */
const VIDES = new Set([
  'de', 'du', 'des', 'la', 'le', 'les', 'un', 'une', 'a', 'au', 'aux', 'en', 'et',
  'ou', 'pour', 'avec', 'sans', 'bio', 'frais', 'fraiche', 'nature', 'environ',
  // Ce qu'une recette écrit pour dire « pas beaucoup ». Ces mots ne nomment
  // rien, et les compter faisait chuter le rappel : « un peu de sel » perdait
  // le sel et tombait sur un beurre demi-sel.
  'peu', 'quelques', 'quelque', 'petit', 'petite', 'gros', 'grosse', 'grand',
  // Au pluriel aussi : « petits oignons » rendait les petits pois, dont « petits » était la tête.
  'petits', 'petites', 'grosses', 'grande', 'grands', 'grandes',
  // HelloFresh redit le nombre en lettres, « 2 pièce(s) Deux oignons » : « deux » ne nomme rien.
  'deux', 'trois', 'quatre', 'cinq', 'six', 'sept', 'huit', 'dix', 'douze',
])

/**
 * Désinence minimale : la recette écrit « oignons », CIQUAL écrit « Oignon ».
 * On ne fait pas de lemmatisation — juste ce qui sert vraiment, mesuré sur le
 * corpus : le pluriel en -s/-x, et le féminin des participes (-ée, -ées).
 */
function racine(m: string): string {
  if (m.length <= 3) return m
  // ⚠️ L'ordre compte : « poireaux » finit aussi par « aux ». Le cas le plus
  // spécifique d'abord, sinon « poireaux » devient « poireal ».
  if (m.endsWith('eaux')) return m.slice(0, -1)          // « poireaux » → « poireau »
  if (m.endsWith('aux')) return m.slice(0, -3) + 'al'    // « chevaux » → « cheval »
  if (m.endsWith('x') || m.endsWith('s')) return m.slice(0, -1)
  return m
}

const mots = (s: string) =>
  pliure(s).split(' ').filter(m => m.length > 1 && !VIDES.has(m)).map(racine)

/**
 * Une recette dit « poulet », CIQUAL a 40 entrées de poulet. Sans préférence,
 * on tombe sur « Poulet au curry, préemballé » au lieu du blanc cru. Ces mots
 * pénalisent les préparations industrielles quand la recette ne les demande pas.
 */
const PENALITES = [
  /pr[ée]emball/i, /appertis/i, /surgel/i, /d[ée]shydrat/i, /reconstitu/i,
  /enrichi/i, /pour nourrisson/i, /all[ée]g[ée]/i, /sp[ée]cialit/i,
]

/**
 * Les mots qui disent qu'on a TRANSFORMÉ l'aliment.
 *
 * Mesuré sur trente ingrédients courants : dix-sept tombaient à côté, et
 * toujours de la même façon — « tomate » rendait « Tomate, séchée », « œuf »
 * rendait « Œuf, en poudre », « pâtes » rendait « Pâté breton ». Une recette
 * calcule alors ses macros sur un aliment qui n'a plus rien à voir : la tomate
 * séchée pèse cinq fois les calories de la fraîche.
 *
 * La pénalité est FORTE, parce qu'une recette qui écrit « tomate » sans
 * précision ne parle jamais de tomate séchée. Elle reste franchissable : une
 * recette qui écrit « tomates séchées » retrouve le mot, et le rappel compense.
 */
const TRANSFORMATIONS = [
  /s[ée]ch[ée]/i, /en poudre/i, /fum[ée]/i, /pur[ée]e/i, /germ[ée]/i,
  /confit/i, /marin[ée]/i, /pan[ée]/i, /farci/i, /au sirop/i, /en conserve/i,
  /lyophilis/i, /concentr[ée]/i, /r[ée]hydrat/i, /pr[ée]par[ée]/i, /assaisonn/i,
  /en croûte/i, /sauc[ée]/i, /aromatis/i, /sucr[ée]/i, /confiture/i,
]

/**
 * « Sans » et « non » nient le mot qui les suit, et lui seul : « Thé vert, infusé, non sucré » n'est pas
 * sucré, mais « non affinée à tartiner (…) aromatisée » reste aromatisée. Mesuré sur le référentiel : 67
 * noms perdaient ainsi une pénalité qui ne les visait pas.
 */
const NIE = /(?<![^\s,(])(?:sans|non)\s+[^\s,()]+/gi
/** Le mot nié ne nomme pas l'aliment : chercher « salé » dans « beurre non salé » choisissait le beurre salé. */
const MOT_NIE = /\bnon \S+/g
/** Les coquilles que les sites publient : « 1 gros formage de chèvre frais » rendait du lait de chèvre, « 50 gr de farne » rien. */
const COQUILLES: Record<string, string> = { formage: 'fromage', farne: 'farine' }

/**
 * Ce que CIQUAL ajoute pour dire « c'est l'état de base ».
 *
 * « Tomate, crue » et « tomate » désignent la même chose : compter « crue »
 * comme un mot en trop faisait perdre l'entrée canonique contre n'importe
 * quelle variante à un seul qualificatif. C'est la cause de la moitié des
 * rattachements faux.
 */
const ETAT_DE_BASE = new Set(['cru', 'crue', 'entier', 'entiere', 'demi', 'standard'])

/** L'état que l'aliment porte dans son nom, plié : « Pois chiche, sec », « Thon, au naturel, appertisé ». */
const SEC = /\b(secs?|seches?|sechee?s?|deshydrate\w*|lyophilise\w*)\b/
const NOMME_CRU = /\bcrue?s?\b/
const APPERTISE = /\bappertise/
const CONCENTRE = /\bconcentre/
const VEGETAL = /\bvegeta/

/**
 * Un aliment qui n'a pas l'état écrit est un autre aliment : assez bas pour que
 * le plus haut score possible (générique et premier mot : 1,458) reste à
 * confirmer, et qu'un aliment du bon état passe devant.
 */
const CONTREDIT = 0.5

/**
 * Ce que l'état écrit demande, ajouté à la demande pour lever les pénalités qui
 * le visent : des tomates en conserve sont appertisées, de la levure sèche est
 * déshydratée, une tomate concentrée est en boîte.
 */
const DEMANDE_PAR_ETAT: Partial<Record<Etat, string>> = {
  conserve: 'appertise en conserve',
  egoutte: 'appertise en conserve',
  sec: 'seche deshydrate lyophilise',
  concentre: 'concentre appertise',
}

/**
 * Une couleur, une forme, un morceau : ils précisent un aliment, ils ne le
 * nomment jamais seuls. « Haricots noirs » rendait « Lieu noir », « poudre de
 * chili » une poudre cacaotée pour bébé, « coeur de céleri » un coeur de porc.
 */
const QUALIFICATIFS = new Set([
  'noir', 'noire', 'blanc', 'blanche', 'rouge', 'vert', 'verte', 'jaune', 'poudre', 'filet', 'preparation',
  'alimentaire', 'coeur',
])

/**
 * Cuit, en conserve ou égoutté n'est ni sec ni cru (« Pâtes sèches, cuites »
 * est cuit) ; cru n'est ni cuit ni appertisé ; sec, concentré et végétal
 * doivent être écrits dans le nom de l'aliment.
 */
function contredit(etats: readonly Etat[], cible: AlimentIndexe): boolean {
  const nom = cible._plie!
  const cuit = cible.state === 'cuit'
  const prepare = etats.some(e => e === 'cuit' || e === 'conserve' || e === 'egoutte')
  return (prepare && !cuit && (SEC.test(nom) || NOMME_CRU.test(nom)))
    || (etats.includes('cru') && (cuit || APPERTISE.test(nom)))
    || (etats.includes('sec') && !SEC.test(nom))
    || (etats.includes('concentre') && !CONCENTRE.test(nom))
    || (etats.includes('vegetal') && !VEGETAL.test(nom))
}

/** Le nom générique que CIQUAL signale explicitement. */
const GENERIQUE = /aliment moyen/i

/**
 * « X au Y » n'est pas du X : c'est du X mélangé à autre chose.
 *
 * « Sel au céleri » était l'aliment LE PLUS rattaché du catalogue — 658 lignes
 * de recette écrivant « sel ». Les mots de liaison sont dans `VIDES`, donc le
 * composite ne payait rien pour ce qu'il ajoute. La pénalité ne s'applique que
 * si la recette n'a pas demandé le complément.
 */
const COMPOSITE = /\b(au|aux|a la|a l|fourre|fourree|sauce)\b/

/** Chiffres, taux et unités : une spécification, jamais un autre aliment. */
const SPEC = /^(\d+|mg|g|kg|ml|cl|l|uht|t\d+|[a-z]\d+)$/

/**
 * Un mot écrit que l'aliment ne porte pas laisse un doute, quel que soit le
 * score : « piment d'Espelette » rendait « Piment, cru », « purée de pommes de
 * terre » une compote de pommes, sûrs. Un aliment qui porte tous les mots passe
 * devant, un autre reste à confirmer. Ne comptent pas les mots qui ne nomment
 * pas l'aliment : un qualificatif (une couleur se juge à part), l'état de base,
 * une spécification, l'état écrit (`contredit`) ; ni ceux d'un synonyme, qui
 * est une décision.
 */
const DOUTE = 0.799
const SUR = 0.8
const MOT_D_ETAT =
  /^(?:(?:pre)?cuite?|bouillie?|crue?|sec|seche|sechee?|deshydrate\w*|lyophilise\w*|concentre\w*|conserve|boite|appertise\w*|egoutte\w*|vegeta\w*)$/
/** Une autre couleur que celle écrite est un autre aliment : « vinaigre de vin blanc » rendait le vin rouge. */
const COULEURS: Record<string, string> = {
  blanc: 'blanc', blanche: 'blanc', rouge: 'rouge', vert: 'vert', verte: 'vert',
  jaune: 'jaune', noir: 'noir', noire: 'noir',
}
const couleurs = (liste: Iterable<string>) => new Set([...liste].filter(m => m in COULEURS).map(m => COULEURS[m]))

function autreCouleur(recherche: readonly string[], cible: AlimentIndexe): boolean {
  const ecrites = couleurs(recherche)
  const portees = couleurs(cible._mots!)
  return ecrites.size > 0 && portees.size > 0 && [...ecrites].every(c => !portees.has(c))
}

function nommeTout(recherche: readonly string[], cible: AlimentIndexe, ignores = new Set<string>()): boolean {
  return !autreCouleur(recherche, cible) && recherche.every(m => cible._mots!.has(m) || ignores.has(m)
    || QUALIFICATIFS.has(m) || ETAT_DE_BASE.has(m) || SPEC.test(m) || MOT_D_ETAT.test(m))
}

/**
 * Ce qui dit comment la recette choisit ou compte l'aliment, jamais lequel
 * (mesure du 17/12 sur 37 recettes du catalogue : « tête d'ail », « belle
 * aubergine », « persil plat », « miel d'acacia », « cacao amer » ; du 18/12 :
 * « carottes nantaises », « oignons botte », « pommes de terre à chair jaune »,
 * « feuilles de thym ») : un premier sans rival qui ne les porte pas est sûr
 * (`sansRival`). Pliés, sans pluriel.
 */
const DESCRIPTIONS = new Set([
  'gousse', 'tete', 'belle', 'beau', 'plat', 'liquide', 'acacia', 'amer', 'amere', 'nantaise', 'botte', 'chair',
  'feuille',
])

/**
 * Le premier porte tous les mots écrits, sauf ceux qui le décrivent, sa tête ne
 * dit rien qu'ils ne disent, il n'est ni transformé ni préparé sans que la
 * recette le demande, il ne contredit pas l'état écrit, et aucun autre aliment
 * qui les porte ne le vaut : il est sûr, même sous `SUR`. Son score n'est alors
 * bas que parce que CIQUAL range les mots écrits dans la queue du nom (« filet
 * mignon de porc » est « Porc, filet mignon, cru » à 0,62), ou qu'il ne dit pas
 * comment la recette le choisit ou le compte (« gousse d'ail », « persil
 * plat »). Un synonyme a déjà décidé : sous `SUR`, son doute est voulu (des
 * lentilles se pèsent sèches ou cuites).
 */
function sansRival(
  recherche: readonly string[], premier: { aliment: AlimentIndexe, score: number },
  autres: ReadonlyArray<{ aliment: AlimentIndexe, score: number }>,
  demandePliee: string, etats: readonly Etat[],
): boolean {
  const porteTout = (a: AlimentIndexe) => nommeTout(recherche, a, DESCRIPTIONS)
  const cible = premier.aliment
  const tete = cible._tete!.size > 0 ? cible._tete! : cible._mots!
  const demande = (p: RegExp) => !p.test(cible._affirme!) || p.test(demandePliee)
  return porteTout(cible)
    && [...tete].every(m => recherche.includes(m) || ETAT_DE_BASE.has(m) || SPEC.test(m))
    && PENALITES.every(demande) && TRANSFORMATIONS.every(demande)
    && !contredit(etats, cible)
    && !autres.some(a => a.aliment !== cible && a.score > premier.score - 1e-9 && porteTout(a.aliment))
}

/**
 * Noms usuels que CIQUAL nomme autrement. Comme `default_duration`, cette table
 * est courte, écrite à la main, et s'étend à partir de ce que la mesure signale.
 * Elle ne remplace pas le rattachement : elle le précède.
 */
export const SYNONYMES: Record<string, string> = {
  'maizena': 'amidon de mais',
  'fecule de mais': 'amidon de mais',
  'cassonade': 'sucre roux',
  'vergeoise': 'sucre roux',
  // CIQUAL nomme la butternut « Courge doubeurre » : « courge butternut » rendait la courge générique.
  'butternut': 'courge doubeurre butternut',
  'courge butternut': 'courge doubeurre butternut',
  // CIQUAL nomme le potimarron par son autre nom : « courge potimarron » rendait la courge générique.
  'potimarron': 'courge hokkaido',
  // Au Québec, l'échalote française est l'échalote ; « échalote » seule y désigne l'oignon vert.
  'echalote francaise': 'echalote',
  'pomme de terre': 'pomme de terre chair ferme',

  /*
   * Mesure du 14/12/2026 sur une base neuve (#1074) : une cible qui répète
   * les qualificatifs de CIQUAL rattache le bon aliment sans en être sûre
   * (« poulet filet sans peau cru » : 0,734), et la ligne restait à confirmer
   * quoi qu'on écrive. Une clé écrite sans mots vides, « cuisse poulet », vaut
   * aussi pour « cuisses de poulet ». Le bouillon d'une recette est le
   * liquide, jamais la poudre.
   */
  'poulet': 'poulet filet',
  'blanc poulet': 'poulet filet',
  'filet poulet': 'poulet filet',
  'escalope poulet': 'poulet filet',
  'cuisse poulet': 'poulet cuisse peau',
  'pilon poulet': 'poulet pilon',
  'escalope dinde': 'dinde escalope',
  'escalope veau': 'veau escalope',
  'magret': 'canard magret',
  'magret canard': 'canard magret',
  'steak hache': 'boeuf hache 15',
  'viande hachee': 'boeuf hache 15',
  'boeuf hache': 'boeuf hache 15',
  'boeuf hachee': 'boeuf hache 15',
  'lardon': 'lardon fume cru',
  'creme fraiche': 'creme de lait 30 mg epaisse rayon frais',
  'creme epaisse': 'creme de lait 30 mg epaisse rayon frais',
  'creme legere': 'creme de lait 15 a 20 mg legere fluide',
  'bouillon volaille': 'bouillon de volaille deshydrate reconstitue',
  'bouillon boeuf': 'bouillon de boeuf deshydrate reconstitue',
  'bouillon legume': 'bouillon de legumes deshydrate reconstitue',

  /*
   * Ce que la MESURE a signalé, sur trente ingrédients courants (18/09/2026).
   *
   * Tous les cas où CIQUAL n'a pas d'entrée simple, et où le rattachement
   * tombait donc sur la variante la plus proche par le nom plutôt que par la
   * chose : « beurre » rendait « Haricot beurre », « pâtes » rendait « Pâté
   * breton », « crème fraîche » rendait « Crème de cassis ».
   *
   * Cette table ne remplace pas le rattachement, elle le précède — et elle est
   * courte à dessein : chaque ligne est une décision qu'on peut relire.
   */
  'beurre': 'beurre 82 mg doux',
  'farine': 'farine de ble tendre froment t55',
  'farine blanche': 'farine de ble tendre froment t55',
  // Le riz d'une recette se pèse cru, comme les pâtes : « 85 g de riz » par part. Sans état, l'aliment cru ;
  // « riz (cuit) » trouve le cuit.
  'riz': 'riz blanc',
  'pates': 'pates seches standard crues',
  'pate': 'pates seches standard crues',
  'spaghetti': 'pates seches standard crues',
  'tagliatelles': 'pates seches standard crues',
  'penne': 'pates seches standard crues',
  'macaroni': 'pates seches standard crues',
  // Un ticket nomme les pâtes par leur forme : « COQUILLETTES » ne trouvait rien, « PATES COQUILLETTES » un
  // pâté.
  'coquillettes': 'pates seches standard crues',
  'pates coquillettes': 'pates seches standard crues',
  'penne rigate': 'pates seches standard crues',
  // « pâtes cuites » rendait « Pâte à pizza cuite », sûre.
  'pates cuites': 'pates seches standard cuites non salees',
  'pates crues': 'pates seches standard crues',
  'sucre': 'sucre blanc',
  'sucre en poudre': 'sucre blanc',
  'creme': 'creme de lait 30 mg epaisse',
  'creme liquide': 'creme de lait 30 mg liquide',
  'creme liquide entiere': 'creme de lait 30 mg liquide',
  'fromage frais': 'fromage blanc aliment moyen',
  'fromage blanc': 'fromage blanc aliment moyen',
  'yaourt': 'yaourt lait fermente ou specialite laitiere nature',
  'yaourt nature': 'yaourt lait fermente ou specialite laitiere nature',
  'jambon': 'jambon cuit superieur',
  'lentilles': 'lentille bouillie cuite eau',
  'lentille': 'lentille bouillie cuite eau',
  'chocolat': 'chocolat noir croquer tablette',
  'chocolat noir': 'chocolat noir croquer tablette',
  'coulis de tomates': 'tomate coulis appertise puree',
  'coulis de tomate': 'tomate coulis appertise puree',
  // Le nom entier : « tomate concentre » rendait la tomate crue, sûre, que « concentré » ne contredit pas
  // sans état écrit, et la pâte de tomates (le mot anglais traduit) un pâté (vérification du 18/12).
  'concentre de tomates': 'tomate concentre appertise',
  'pate de tomates': 'tomate concentre appertise',
  'huile': 'huile olive vierge extra',

  /*
   * Trouvés en CONTRÔLANT la production par échantillon, après la correction du
   * score — c'est-à-dire par un autre chemin que le corpus de trente, qui ne
   * les couvrait pas. Ce sont les deux aliments les PLUS rattachés du
   * catalogue, et les deux tombaient à côté :
   *
   *  · « sel » rendait « Sel au céleri » — 658 lignes ;
   *  · « eau » rendait « Eau de vie », c'est-à-dire de l'alcool à 40° là où la
   *    recette met de l'eau — 171 lignes. Sur les macros, l'écart est total.
   *
   * La leçon vaut d'être écrite : un corpus de trente cas bien choisis ne
   * remplace pas un comptage sur ce qui est réellement rattaché.
   */
  'sel': 'sel blanc alimentaire iode non fluore',
  'sel fin': 'sel blanc alimentaire iode non fluore',
  'gros sel': 'sel marin gris non iode non fluore',
  'fleur de sel': 'sel marin gris non iode non fluore',
  'eau': 'eau du robinet',
  'eau froide': 'eau du robinet',
  'eau chaude': 'eau du robinet',
  'eau tiede': 'eau du robinet',
  'sauce soja': 'sauce soja preemballee',
  'soja sauce': 'sauce soja preemballee',

  /*
   * Et ceux que le score seul ne peut pas trancher, parce que le français
   * courant et CIQUAL ne nomment pas la même chose : « jambon » veut dire
   * jambon CUIT dans une recette française, et « 200 g de lentilles » est un
   * poids de lentilles SÈCHES, celui qu'on achète et qu'on pèse.
   */
  'des de jambon': 'jambon cuit superieur',
  'lait': 'lait entier uht',
  'sauce tomate': 'tomate coulis appertise puree',
  'eau de fleur d oranger': 'eau de fleur d oranger',

  /*
   * Mesure du 14/12/2026 sur les recettes héritées : « un sachet de levure »
   * est la levure chimique, jamais la levure alimentaire ; le sucre glace est
   * un sucre blanc, pas roux ; le chèvre frais, un fromage.
   */
  'levure': 'levure chimique poudre lever',
  'levure fraiche': 'levure de boulanger compressee',
  'sucre glace': 'sucre blanc',
  'chevre frais': 'fromage de chevre frais lait pasteurise ou cru',
  'sauce mayonnaise': 'mayonnaise preemballee',
  // Le référentiel n'a pas de bouquet garni : des herbes fraîches, pas le seul thym.
  'bouquet garni': 'herbes aromatiques fraiches aliment moyen',
  // Le coeur du céleri est le pied du céleri branche, pas la boule du céleri-rave.
  'coeur de celeri': 'celeri branche',
  // Sans précision, la forme de tous les jours : pas le pain de mie au son, ni l'épi de maïs cuit.
  'pain de mie': 'pain de mie courant',
  'mais doux': 'mais doux appertise egoutte',
  // CIQUAL n'a ni l'un ni l'autre ; un mot commun choisissait le vinaigre de vin rouge et le piment frais
  // (vérification du 17/12) : le vinaigre tout court, le piment séché moulu le plus proche.
  'vinaigre de vin blanc': 'vinaigre',
  'piment d espelette': 'poivre de cayenne piment',

  /*
   * Vérification du 17/12 sur 42 recettes du catalogue : des aliments courants
   * rattachés sans certitude, tous à confirmer, ou à côté. Le premier mot
   * d'« sel et poivre » dit l'assaisonnement.
   */
  'farine t45': 'farine de ble tendre froment t45',
  'farine t55': 'farine de ble tendre froment t55',
  'mozzarella': 'mozzarella au lait de vache',
  'lard fume': 'lardon fume cru',
  'ciboulette': 'ciboule ciboulette fraiche',
  'jaune d oeuf': 'oeuf jaune cru',
  'blanc d oeuf': 'oeuf blanc cru',
  'viande hachee de boeuf': 'boeuf hache 15',
  'gousse de vanille': 'vanille gousse',
  'sel et poivre': 'sel blanc alimentaire iode non fluore',
  'poivre et sel': 'poivre noir poudre',
  'chair de tomate': 'tomate pulpe appertisee',
  'salade': 'salade verte crue',
  'salade en sachet': 'salade verte crue',
  // « 75 g de gingembre frais » : la ligne perd « frais », et la racine est ce qu'une recette pèse.
  'gingembre': 'gingembre racine crue',
  'tahini': 'tahin puree sesame',
  'tahin': 'tahin puree sesame',
  /*
   * Vérification finale du 17/12 : à score égal, le nom le plus court passait
   * devant l'aliment nommé (le sucre roux, le beurre salé, le céleri-rave, la
   * graine de coriandre, le magret, la pomme sèche) ; « pamplemousse » rendait
   * le pamplemousse chinois, et « poisson » une croquette frite. CIQUAL n'a pas
   * de poisson cru moyen : le cuit moyen tient compte des poissons gras comme
   * des maigres, qu'une espèce choisie trahirait.
   */
  'sucre semoule': 'sucre blanc',
  'beurre mou': 'beurre 82 mg doux',
  'beurre pommade': 'beurre 82 mg doux',
  'celeri': 'celeri branche',
  'pamplemousse': 'pomelo',
  'coriandre': 'coriandre fraiche',
  'canard': 'canard viande peau',
  'pomme': 'pomme pulpe',
  'poisson': 'poisson cuit',
  'fond de volaille': 'bouillon de volaille deshydrate reconstitue',
  // Vérification finale du 17/12 : le nom courant que CIQUAL écrit autrement (la muscade, le bicarbonate, le
  // bœuf à braiser), ou un voisin de nom pris pour l'aliment (« bourguignon » rendait le plat, « pâte
  // d'olive » un pâté, « baie rose » un vin rosé). CIQUAL n'a ni baie rose ni poivre vert : l'épice moyenne
  // et le poivre noir ; ni beurre de noisette : la noisette, qu'il est.
  'muscade': 'noix de muscade',
  'bicarbonate de sodium': 'bicarbonate de soude',
  'filet de sole': 'sole crue',
  'bourguignon': 'boeuf pot au feu',
  'boeuf a braiser': 'boeuf pot au feu',
  'beurre de noisette': 'noisette',
  'pate d olive': 'tapenade',
  'graine de courge': 'cucurbitacees graine',
  'puree de fraise': 'fraise crue',
  'baie rose': 'epice aliment moyen',
  'poivre vert': 'poivre noir poudre',
  // Ajoutés au portage Python seuls : l'original les rattrape, la fixture de parité ne vérifiait que ses clés.
  'jambon blanc': 'jambon cuit superieur',
  'noix de beurre': 'beurre 82 mg doux',
  'beurre de cacahuete': 'beurre de cacahuete pate d arachide',
  'lait d amande': 'boisson a l amande nature non sucree non enrichie preemballee',
  'lait d avoine': 'boisson a base d avoine nature preemballee',
  'lait de riz': 'boisson au riz nature preemballee',
  'lait de soja': 'boisson au soja nature non enrichie preemballee',
  'pates sans gluten': 'pates seches sans gluten crues',
  'saint jacques': 'coquille saint jacques noix crue',
  'noix de saint jacques': 'coquille saint jacques noix crue',
  // Vérification du 17/12, tour 7. CIQUAL n'a ni couenne ni sucre de canne : la poitrine, qui porte la
  // couenne, et le sucre roux, qui est de canne. La farine tout usage de ricardo est la farine courante.
  'couenne': 'porc poitrine crue',
  'couenne de porc': 'porc poitrine crue',
  'bouillon de poulet': 'bouillon de volaille deshydrate reconstitue',
  'farine tout usage': 'farine de ble tendre froment t55',
  'sucre de canne': 'sucre roux',
  'sucre de canne blond': 'sucre roux',
  'sucre a glacer': 'sucre blanc',
  'baguette': 'pain baguette courante',
  // Une recette pèse la noix de coco râpée, sèche ; à score égal, le frais passerait devant.
  'noix de coco': 'noix de coco amande seche',
  // Vérification du 18/12, tour 8 : le nom courant que CIQUAL écrit autrement (la moutarde de Dijon, le
  // parmesan, la crème à 35 % à fouetter, le paleron que le Québec appelle palette), ou un voisin de nom
  // pris pour l'aliment (« poivre rose » rendait un vin rosé, « champignons » un cèpe sûr). Les noix
  // d'une recette sont des cerneaux secs ; la poudre d'amandes est d'amandes émondées.
  // CIQUAL n'a ni garam masala ni ras el hanout : l'épice moyenne, comme la baie rose.
  'moutarde de dijon': 'moutarde',
  'fromage parmesan': 'parmesan',
  'poivre rose': 'epice aliment moyen',
  'grain de poivre rose': 'epice aliment moyen',
  'garam masala': 'epice aliment moyen',
  'ras el hanout': 'epice aliment moyen',
  'champignon': 'champignon de paris ou champignon de couche',
  'champignon blanc': 'champignon de paris ou champignon de couche',
  'palette de boeuf': 'boeuf paleron cru',
  'roti de palette de boeuf': 'boeuf paleron cru',
  'creme 35': 'creme de lait 30 mg semi epaisse uht',
  'creme 35 a fouetter': 'creme de lait 30 mg semi epaisse uht',
  'creme a fouetter': 'creme de lait 30 mg semi epaisse uht',
  'extrait de vanille': 'vanille extrait aqueux',
  'noix': 'noix sechee cerneaux',
  'poudre d amande': 'amande mondee',
  'amande en poudre': 'amande mondee',
  // Le Québec dit poudre à pâte la levure chimique (elle rendait un pâté) et sauce soya la sauce soja ;
  // le bœuf haché mi-maigre y a au plus 23 % de gras, le maigre 17. Le piment doux est le paprika.
  'poudre a pate': 'levure chimique ou poudre a lever',
  'sauce soya': 'sauce soja preemballee',
  'boeuf hache mi maigre': 'boeuf hache 20',
  'boeuf hache maigre': 'boeuf hache 15',
  'piment doux': 'paprika',
  'chocolat noir amer': 'chocolat noir a 70 cacao minimum extra degustation tablette',
  'orge perle': 'orge perlee crue',
  'pleurote': 'champignon pleurote crue',
  'bouillon de champignon': 'bouillon de legumes deshydrate reconstitue',
  'piment de la jamaique': 'epice aliment moyen',
  'nutella': 'pate a tartiner chocolat et noisette',
  'chamallow': 'guimauve ou marshmallow',
  'marshmallow': 'guimauve ou marshmallow',
  'prosecco': 'vin blanc mousseux',
  'vin mousseux': 'vin blanc mousseux',
  'limoncello': 'liqueur',
  'poivre du moulin': 'poivre noir poudre',
  'vanille de madagascar': 'vanille gousse',
  'filet anchois': 'anchois',
  'epice cinq parfums': 'epice aliment moyen',
  'cinq parfums': 'epice aliment moyen',
  'puree': 'pomme de terre puree aliment moyen',
  // Banc du 18/12, tour 4 : 95 fiches du catalogue sur 122 sans valeurs. CIQUAL n'écrit l'origan et les
  // herbes de Provence que séchés, le chocolat pâtissier « à pâtisser », le yaourt grec « à la grecque »,
  // le nuoc-mâm en sauce du commerce ; le kirsch et l'armagnac sont des eaux-de-vie, le sel de Guérande un
  // sel gris. Ni paprika fumé, ni épices mexicaines, ni chili, ni bouillon de poule : le plus proche.
  'sucre fin': 'sucre blanc',
  'chocolat patissier': 'chocolat noir 40 cacao minimum patisser tablette',
  'chocolat a patisser': 'chocolat noir 40 cacao minimum patisser tablette',
  'yaourt grec': 'yaourt a la grecque nature',
  'origan': 'origan seche',
  'herbes de provence': 'herbes de provence sechees',
  'kirsch': 'eau de vie',
  'armagnac': 'eau de vie de vin type armagnac cognac',
  'cognac': 'eau de vie de vin type armagnac cognac',
  'sel de guerande': 'sel marin gris non iode non fluore',
  'sel gris': 'sel marin gris non iode non fluore',
  'sel gris fin': 'sel marin gris non iode non fluore',
  'nuoc mam': 'sauce nuoc mam ou sauce au poisson preemballee',
  'morille': 'champignon morille crue',
  'paprika fume': 'paprika',
  'paprika fume en poudre': 'paprika',
  'epices mexicaines': 'epice aliment moyen',
  'chili en poudre': 'poivre de cayenne piment',
  'bouillon de poule': 'bouillon de volaille deshydrate reconstitue',
  // Vérification du 18/12, tour 10 : 32 fiches du catalogue sur 37 sans valeurs. Le riz à risotto est un riz
  // blanc, les grenailles des pommes de terre, les linguine des pâtes, la fleurette une crème liquide, les
  // « champignons bruns » des champignons de Paris, la farine de semoule une semoule fine, la mie de pain du
  // pain. CIQUAL n'a ni burrata, ni banyuls, ni macis, ni citronnelle, ni ail des ours, ni fondant : la
  // mozzarella qui l'enveloppe, le vin doux, la muscade dont il est l'écorce, les herbes fraîches, le sucre.
  // Une pâte à tarte sans autre mot est brisée ; « 50 g Pins » de HelloFresh, des pignons.
  'riz arborio': 'riz blanc',
  'riz carnaroli': 'riz blanc',
  'riz rond': 'riz blanc',
  'riz a risotto': 'riz blanc',
  'grenaille': 'pomme de terre chair ferme',
  'pomme de terre grenaille': 'pomme de terre chair ferme',
  'linguine': 'pates seches standard crues',
  'burrata': 'mozzarella au lait de vache',
  'couscous': 'graine de couscous semoule de ble dur precuite crue',
  'farine de semoule': 'semoule de ble dur crue',
  'mie de pain': 'pain baguette courante',
  'foie gras mi cuit': 'foie gras canard entier cuit',
  'banyuls': 'vin doux',
  'macis': 'noix de muscade',
  'citronnelle': 'herbes aromatiques fraiches aliment moyen',
  'ail des ours': 'herbes aromatiques fraiches aliment moyen',
  'pak choi': 'chou chinois ou pak choi ou pe tsai cru',
  'champignon brun': 'champignon de paris ou champignon de couche',
  'pins': 'pignon de pin',
  'creme fleurette': 'creme de lait 30 mg semi epaisse uht',
  'sauce poisson': 'sauce nuoc mam ou sauce au poisson preemballee',
  'sauce au poisson': 'sauce nuoc mam ou sauce au poisson preemballee',
  'pepites de chocolat': 'chocolat noir 40 cacao minimum patisser tablette',
  'pepites de chocolat noir': 'chocolat noir 40 cacao minimum patisser tablette',
  'mini tortilla': 'tortilla souple a garnir a base de ble',
  'tomate roma': 'tomate crue',
  'tomate mure': 'tomate crue',
  'figue violette': 'figue crue',
  'baton de cannelle': 'cannelle poudre',
  'pate a tarte': 'pate brisee crue',
  'fromage frais aux herbes': 'specialite fromagere non affinee a tartiner aromatisee ail et fines herbes',
  'pate de speculoos': 'speculoos',
  'fondant blanc': 'sucre blanc',
}

const ARTICLES = new Set(['de', 'du', 'des', 'la', 'le', 'les', 'un', 'une', 'au', 'aux', 'en', 'et'])

/**
 * Une clé se cherche aussi sans ses articles : « lait de soja bio » trouve
 * « lait de soja ». Celle qui perdrait un mot qui porte le sens (« fromage
 * frais » n'est pas « fromage ») ne se réduit pas. Une clé écrite l'emporte.
 */
let parMots: Record<string, string> | null = null
function synonymesParMots(): Record<string, string> {
  parMots ??= {
    ...Object.fromEntries(
      Object.entries(SYNONYMES)
        .filter(([cle]) => cle.split(' ').every(m => m.length === 1 || ARTICLES.has(m) || !VIDES.has(m)))
        .map(([cle, cible]) => [mots(cle).join(' '), cible]),
    ),
    ...SYNONYMES,
  }
  return parMots
}

export interface AlimentIndexe {
  id: string
  name: string
  state: string
  _mots?: Set<string>
  /** Les mots de la TÊTE du nom : ce qui précède la première virgule. */
  _tete?: Set<string>
  _plie?: string
  /** Le nom sans ce qu'il nie : « Salade verte, crue, sans assaisonnement » n'est pas assaisonnée. */
  _affirme?: string
}

/**
 * Prépare l'index une fois : 3 185 aliments, on ne veut pas replier à chaque ligne.
 *
 * On garde la TÊTE à part, parce que CIQUAL nomme ses aliments « Tête,
 * qualificatifs » : « Tomate, crue », « Beurre à 82% MG, doux », « Sel blanc
 * alimentaire, iodé, non fluoré (marin, ignigène ou gemme) ». La tête est
 * l'aliment ; le reste le précise.
 *
 * Compter la queue dans la précision punissait les entrées CANONIQUES, qui
 * sont justement celles que CIQUAL décrit le plus longuement : « sel » perdait
 * contre « Beurre à 80% MG, demi-sel », dont la tête ne parle même pas de sel.
 * 217 lignes de recette annonçaient du beurre là où il y a du sel.
 */
export function indexer(aliments: AlimentIndexe[]): AlimentIndexe[] {
  for (const a of aliments) {
    a._mots = new Set(mots(a.name))
    a._tete = new Set(mots(a.name.split(/[,(]/)[0]))
    a._plie = pliure(a.name)
    a._affirme = a.name.replace(NIE, '')
  }
  return aliments
}

/**
 * Score de Jaccard pondéré : la part des mots de la recette retrouvés dans le nom
 * CIQUAL, moins une pénalité pour les mots CIQUAL en trop (une entrée très
 * spécifique ne doit pas gagner contre une entrée générique).
 */
function score(
  recherche: string[], cible: AlimentIndexe, prefereCru: boolean,
  /** La demande PLIÉE, accents retirés. Voir `pasDemande`. */
  demandePliee: string,
  etats: readonly Etat[],
): number {
  // La TÊTE porte l'aliment ; la queue le précise. On mesure sur la tête, et la
  // queue ne peut qu'ajouter — jamais retrancher.
  const c = cible._tete!.size > 0 ? cible._tete! : cible._mots!
  const queue = cible._mots!
  if (!recherche.length || !c.size) return 0
  const partages = recherche.filter(m => c.has(m))
  // Un qualificatif ne nomme l'aliment qu'avec un autre mot cherché, de sa tête
  // ou de sa queue : « coeur de bœuf » est « Coeur, boeuf, cru », « coeur de
  // céleri » n'est pas « Coeur, porc, cru ».
  const nommes = recherche.filter(m => !QUALIFICATIFS.has(m) && queue.has(m))
  if (!partages.length || !nommes.length) return 0
  const communs = partages.length

  // ⚠️ « Tomate, crue » ne parle pas d'autre chose que de tomate : les mots
  //    d'ÉTAT DE BASE ne comptent pas comme des mots en trop. Sans cela,
  //    l'entrée canonique perd contre n'importe quelle variante à un seul
  //    qualificatif — « Tomate, séchée » gagnait, et les macros avec.
  // Les chiffres et les unités décrivent une spécification, pas un autre
  // aliment : « Beurre à 82% MG, doux » parle bien de beurre. Les compter
  // comme des mots en trop faisait perdre le beurre contre le haricot beurre.
  const enTrop = [...c].filter(m =>
    !recherche.includes(m) && !ETAT_DE_BASE.has(m) && !SPEC.test(m)).length
  const utiles = communs + enTrop

  const rappel = communs / recherche.length          // ai-je retrouvé ce que je cherche ?
  const precision = communs / Math.max(1, utiles)     // la cible parle-t-elle d'autre chose ?
  let s = (2 * rappel * precision) / (rappel + precision)   // moyenne harmonique

  /*
   * On ne pénalise QUE ce que la recette n'a pas demandé.
   *
   * Une recette qui écrit « tomate » ne parle jamais de tomate séchée — mais
   * une qui écrit « coulis de tomates » demande bien une purée, et lui reprocher
   * le mot « purée » revenait à lui refuser la seule entrée qui lui convienne.
   * La pénalité porte sur l'écart au demandé, pas sur le mot en soi.
   */
  /*
   * ⚠️ On compare à la demande PLIÉE, pas aux mots retenus.
   *
   *    `mots()` retire les mots vides, dont « au » et « aux » — si bien que la
   *    garde « sauf si on l'a demandé » ne se déclenchait JAMAIS pour un
   *    composite : « riz au lait » perdait contre « Riz, mélange de variétés ».
   *    Et `\b` ne s'apparie pas autour d'un accent, donc « à la » et « fourré »
   *    n'étaient jamais reconnus non plus.
   */
  const pasDemande = (p: RegExp) => p.test(cible._affirme!) && !p.test(demandePliee)
  for (const p of PENALITES) if (pasDemande(p)) { s *= 0.6; break }
  for (const p of TRANSFORMATIONS) if (pasDemande(p)) { s *= 0.45; break }
  /*
   * Un composite doit perdre contre l'aliment simple, sauf si on l'a demandé.
   *
   * On ne regarde que la TÊTE du nom — avant la première virgule, la première
   * parenthèse et le premier « ou ». « Sel au céleri » est bien un composite ;
   * « Fromage blanc nature ou aux fruits (aliment moyen) » ne l'est pas, son
   * « aux » ouvre une alternative, pas un mélange.
   */
  const tete = pliure(cible.name.split(/[,(]|\bou\b/)[0])
  /*
   * 0,7 et non 0,5 : à 0,5 la pénalité faisait passer sous le seuil des
   * aliments dont le composite est la SEULE entrée — « mozzarella » n'avait
   * plus aucun rattachement, donc disparaissait des macros, donc pouvait faire
   * tomber la couverture de la recette sous 75 % et la priver de macros.
   * Elle doit départager, pas éliminer.
   */
  if (COMPOSITE.test(tete) && !COMPOSITE.test(demandePliee)) s *= 0.7
  // CIQUAL nomme ses entrées génériques : quand elle existe, c'est CELLE-LÀ
  // qu'une recette sans précision désigne.
  if (GENERIQUE.test(cible.name)) s *= 1.08
  if (prefereCru && !etats.includes('cuit') && cible.state === 'cuit') s *= 0.75

  /**
   * ⚠️ Sans cela, « carotte » choisit « Bœuf aux carottes » : un plat composé a
   * le même score qu'un ingrédient simple, et l'ordre d'index tranche au hasard.
   * Une recette calculerait alors ses macros sur du bœuf. On privilégie l'entrée
   * dont le PREMIER mot significatif est celui qu'on cherche — c'est le nom de
   * la chose, pas un complément.
   */
  const teteCible = [...c][0]
  if (teteCible && teteCible === recherche[0]) s *= 1.35

  // Ce que la recette demande et que seule la QUEUE porte : « lait demi-écrémé »
  // contre « Lait demi-écrémé, UHT ». Un bonus, jamais une pénalité.
  const dansLaQueue = recherche.filter(m => !c.has(m) && queue.has(m)).length
  if (dansLaQueue > 0) s *= 1 + 0.12 * dansLaQueue
  if (contredit(etats, cible) || autreCouleur(recherche, cible)) s *= CONTREDIT

  return s
}

/** Le seuil sous lequel on refuse de rattacher. Réglé sur le corpus, voir la mesure. */
export const SEUIL = 0.34

function sansNegationNiCoquille(plie: string): string {
  const affirme = plie.replace(MOT_NIE, '').replace(/ +/g, ' ').trim()
  return affirme.split(' ').map(m => COQUILLES[m] ?? m).join(' ')
}

export function rattacher(
  nomRecette: string,
  index: AlimentIndexe[],
  /** `etats` : l'état que la ligne écrit (`analyser`) ; un aliment qui ne l'a pas reste sous 0,8. */
  options: { prefereCru?: boolean, etats?: readonly Etat[] } = {},
): Correspondance | null {
  /*
   * Le synonyme se cherche sur la forme NETTOYÉE, pas sur le texte brut :
   * « de la farine » et « farine » désignent la même chose, et n'en trouver
   * qu'une des deux dans la table revenait à ce que la moitié des recettes
   * passe à côté. On cherche les deux, le texte brut d'abord — il peut porter
   * une expression que le nettoyage casserait.
   */
  // « Viande de bœuf » est du bœuf : « viande » en tête choisissait « Viande des Grisons ». Le poulet jaune est
  // une race que CIQUAL ne nomme pas, pas une couleur : « jaune » cachait le poulet de son synonyme.
  const plie = pliure(nomRecette).replace(/^viandes? d(?:e|u)? (?=\S)/, '').replace(/\b(poulets?) jaunes?\b/, '$1')
  // Le nom du référentiel écrit en entier (le remplaçant que propose l'IA) se lit tel quel : « non salées »
  // y départage les pâtes cuites des crues.
  const nom = index.some(a => a._plie === plie) ? plie : sansNegationNiCoquille(plie)
  const nettoye = mots(nom).join(' ')
  const canonique = SYNONYMES[nom] ?? synonymesParMots()[nettoye] ?? nom
  const recherche = mots(canonique)
  if (!recherche.length) return null

  const etats = options.etats ?? []
  const demandePliee = [pliure(canonique), ...[...etats].sort().map(e => DEMANDE_PAR_ETAT[e] ?? '')].join(' ')
  const parSynonyme = canonique !== nom
  const secNonDemande = !etats.includes('sec')
  let meilleur: AlimentIndexe | null = null
  let meilleurScore = 0
  let meilleurComplet = false
  const retenus: Array<{ aliment: AlimentIndexe, score: number }> = []
  for (const a of index) {
    const s = score(recherche, a, options.prefereCru ?? true, demandePliee, etats)
    if (s < SEUIL) continue
    retenus.push({ aliment: a, score: s })
    const complet = parSynonyme || nommeTout(recherche, a)
    if (meilleurComplet && !complet) continue
    if (s > meilleurScore || (complet && !meilleurComplet)) {
      meilleurScore = s; meilleur = a; meilleurComplet = complet; continue
    }
    /*
     * ⚠️ À score ÉGAL, le vainqueur dépendait de l'ordre de lecture de la base
     *    — c'est-à-dire de `gen_random_uuid()`. La même URL ingérée deux fois
     *    donnait deux aliments différents, donc deux jeux de macros, et un
     *    `db reset` rebattait tout le catalogue. On départage sur le nom : le
     *    plus court d'abord, qui est le plus générique, puis l'alphabet.
     */
    if (meilleur && Math.abs(s - meilleurScore) < 1e-9) {
      // Une cible de synonyme qui écrit le nom entier d'un aliment le désigne :
      // « coriandre fraiche » perd « fraiche », mot vide, et la graine, plus
      // courte, passait devant.
      const nommeA = parSynonyme && a._plie === canonique
      const nommeMeilleur = parSynonyme && meilleur._plie === canonique
      // Puis le frais passe devant le séché que la ligne ne demande pas : « 2 pêches » rendait « Pêche,
      // sèche », plus courte.
      const secA = secNonDemande && SEC.test(a._plie!)
      const secMeilleur = secNonDemande && SEC.test(meilleur._plie!)
      if (nommeA !== nommeMeilleur) {
        if (nommeA) meilleur = a
      } else if (secA !== secMeilleur) {
        if (!secA) meilleur = a
      } else if (a.name.length < meilleur.name.length
          || (a.name.length === meilleur.name.length && a.name < meilleur.name)) {
        meilleur = a
      }
    }
  }

  if (!meilleur || meilleurScore < SEUIL) return null
  /*
   * Le score RENDU est borné à 1, celui qui a servi à comparer ne l'est pas.
   *
   * Les bonus sont multiplicatifs — tête de nom, entrée générique, mot trouvé
   * dans la queue — et peuvent dépasser 1. C'est sans importance pour choisir
   * le vainqueur, mais `confidence` est une CONFIANCE : elle se lit entre 0 et
   * 1, la base le vérifie, et c'est elle qui décide du verrou de relecture.
   */
  const confiance = Math.min(meilleurComplet ? 1 : DOUTE, meilleurScore)
  const sur = !parSynonyme
    && sansRival(recherche, { aliment: meilleur, score: meilleurScore }, retenus, demandePliee, etats)
  return {
    foodId: meilleur.id,
    nom: meilleur.name,
    score: Number((sur ? Math.max(SUR, confiance) : confiance).toFixed(3)),
  }
}
