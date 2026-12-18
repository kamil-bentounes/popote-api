/**
 * Analyse d'une ligne d'ingrédient de recette française.
 *
 * Mesuré sur 475 lignes réelles : 24 % en masse, 9 % en volume, 23 % en cuillères,
 * 27 % en compte, 16 % sans aucune quantité. Cette fonction rend cette structure
 * explicite ; la conversion en grammes vient ensuite (cascade de résolution).
 */
import { MARQUE_DISTRIBUTEUR } from './partage/texte.ts'

export type Forme = 'masse' | 'volume' | 'cuillere' | 'compte' | 'aucune' | 'section'

/** L'état de l'aliment que la ligne écrit : il dit lequel peser (`rattacher`). */
export type Etat = 'cuit' | 'cru' | 'sec' | 'concentre' | 'conserve' | 'egoutte' | 'vegetal'

export interface LigneAnalysee {
  brut: string
  /** Quantité numérique, si elle est écrite. */
  qte: number | null
  /** Unité telle qu'écrite, normalisée (« c. à soupe », « g », « cl »…). */
  unite: string | null
  /** Le nom de l'aliment, débarrassé de la quantité et des précisions de préparation. */
  aliment: string
  forme: Forme
  /** Précisions retirées du nom : « finement haché », « coupé en dés »… */
  preparation: string | null
  /** Lus sur toute la ligne, parenthèses et préparation comprises. */
  etats: Etat[]
}

/** « 1/2 », « 1 1/2 », « 2,5 », « ½ » — les recettes écrivent tout cela. */
const FRACTIONS: Record<string, number> = {
  '½': 0.5, '⅓': 1 / 3, '⅔': 2 / 3, '¼': 0.25, '¾': 0.75, '⅛': 0.125,
}

function nombre(s: string): number | null {
  const t = s.trim().replace(',', '.')
  if (t in FRACTIONS) return FRACTIONS[t]
  // « 1 1/2 » ou « 1 ½ »
  const mixte = t.match(/^(\d+)\s*(?:(\d+)\/(\d+)|([½⅓⅔¼¾⅛]))$/)
  if (mixte) {
    const base = Number(mixte[1])
    const frac = mixte[4] ? FRACTIONS[mixte[4]] : Number(mixte[2]) / Number(mixte[3])
    return base + frac
  }
  const fraction = t.match(/^(\d+)\/(\d+)$/)
  if (fraction) return Number(fraction[1]) / Number(fraction[2])
  // « 60 à 70 g », « 150 ou 200 g » : on prend le milieu, et on le dit dans la forme
  const plage = t.match(/^(\d+(?:\.\d+)?)\s*(?:à|-|ou)\s*(\d+(?:\.\d+)?)$/)
  if (plage) return (Number(plage[1]) + Number(plage[2])) / 2
  const simple = t.match(/^(\d+(?:\.\d+)?)$/)
  return simple ? Number(simple[1]) : null
}

/** « cuillère », « cuiller », « cuil. » : les points se retirent avec ceux de « c. à s. ». */
const CUIL = 'cuill?(?:[eè]?re?s?)?'
/** Unités de masse et de volume, avec leurs graphies rencontrées. */
const MASSE = /^(g|gr|gramm?es?|kg|kilos?|kilogramm?es?|mg)$/i
const VOLUME = /^(ml|cl|dl|l|litres?|centilitres?|millilitres?)$/i
const CUILLERE = new RegExp(
  // « c.à.s », « c. à s. », « c à soupe », « c-a-soupe » (marmiton) : les points peuvent être partout.
  `^(c[.-]?\\s*[àa][.-]?\\s*(?:s|c|soupe|caf[ée])\\.?|${CUIL}\\.?(?:\\s*[àa]\\s*(?:soupe|caf[ée]))?` +
  '|c[àa]?[sc]|pinc[ée]es?|poign[ée]es?|verres?|fl[ûu]tes?|bols?|tasses?|sachets?|gousses?|brins?|branches?' +
  '|bouquets?|bottes?|feuilles?|filets?|traits?|noix|noisettes?|tranches?|rondelles?|louches?|doses?' +
  '|briquettes?' +
  // jow abrège : « 2 tran. Jambon cru », « 1/4 gou. Ail », « 1/10 bou. Menthe », « 1 pinc. Paprika ».
  '|(?:tran|gou|bou|pinc)\\.' +
  // Les contenants : le foyer en dit le poids pour un aliment (`quantity.container_of`, côté API).
  '|pots?|bo[îi]tes?|conserves?|paquets?|bouteilles?|bocal|bocaux)$', 'i')
/** « 1 petit pot de crème », « 1 grosse poignée d'épinards », « 1 bonne pincée de sel » : la taille précise l'unité sans la cacher. */
const TAILLE = /^(?:petite?s?|gros|grosses?|grande?s?|bonnes?|belles?|beaux?)$/i
const CONTENANTS = new Set(['pot', 'boîte', 'conserve', 'sachet', 'paquet', 'bouteille', 'bocal'])
/** « 1 boîte de pois chiches (400 g) » : le poids du contenant écrit à côté de lui pèse la ligne. */
const CONTENU = /\(\s*(?:environ\s+)?(\d+(?:[.,]\d+)?)\s*([^\s()]+)\s*\)/gi
/** Ricardo l'écrit après « de » : « 1 paquet de 12 g de morilles », « 1 pot de 680 g ou 540 ml de griottes ». */
const CONTENU_AVANT_L_ALIMENT =
  /^\s*de\s+(\d+(?:[.,]\d+)?)\s*(\S+)(?:\s+ou\s+\d+(?:[.,]\d+)?\s*\S+)?\s+(?=(?:de|du|des)\s|d['’])/i
/** « 1 gigot d'agneau de 2,5 kg » : le poids d'une pièce s'écrit aussi après son nom. */
const POIDS_APRES_LE_NOM = /\s+de\s+(?:environ\s+)?(\d+(?:[.,]\d+)?)\s*([^\s,;()]+)(?:\s+environ\b)?/gi

/**
 * cuisineaz écrit « 2 gousse(s) Ail », « 1 pièce(s) Oignon(s) » : la marque du
 * pluriel n'est pas une parenthèse à ôter avec ce qu'elle contient, le mot qui
 * la porte reste.
 */
const MARQUE_DU_PLURIEL = /(?<=[\p{L}\d_])\((?:e?s|x)\)/giu
const MOT_MARQUE = /^\S+\((?:e?s|x)\)\s/i
/** « 3 pièces de poireau », « 1 unité Oignon » se comptent comme « 3 poireaux » : le mot ne pèse rien, l'aliment dit son poids. */
const PIECES = /^(?:pi[èe]ces?|unit[ée]s?)\s+/i
/** « 1 pièce(s) Demi-baguette » est une moitié de baguette, « 1 demi cuillère à café » une demi-cuillère. */
const DEMI = /^demi[-\s]+(?=[\p{L}\d_])/iu
/** « une pincée de sel » compte une pincée ; « un peu de sel » ne compte rien : l'article ne se lit qu'avant une unité. */
const ARTICLE = /^une?\s+/i
/** « quelques brins de coriandre » ne dit pas combien de brins, mais le brin n'est pas l'aliment. */
const QUELQUES = /^quelques\s+/i
/** La mesure de ricardo s'écrit entre l'unité et « de » : « 225 g (1 tasse) de beurre ». */
const PREPOSITION = /^\s*(?:\([^)]*\)\s*)?(?:de\s+|du\s+|des\s+|d['’]\s*)/i
/** L'adjectif de l'unité, pas de l'aliment : « 5 tranches fines de jambon », « 1 c. à café rase de sel ». */
const ADJECTIF_D_UNITE = /^(?:fines?|[ée]paisses?|rases?|bomb[ée]es?)\s+(?=(?:de|du|des)\s|d['’])/i
/**
 * Après une virgule, la ligne dit comment préparer l'aliment (« beurre non salé, froid et coupé en dés ») ; un
 * article y nomme la partie qu'on en garde (« 2 citrons, le zeste râpé »), qui reste.
 */
const PRECISION = /,(?!\s*(?:le|la|les)\s|\s*l['’])/i
/** La partie de la recette qui reçoit l'aliment : « crème liquide entière pour la mousse », « persil pour décorer ». */
const DESTINATION = /\s+pour\s+(?:(?:la|le|les)\s|l['’]|d[ée]corer(?![\p{L}\d_])|servir(?![\p{L}\d_])).*$/iu
/** Ce qu'on ajoute à part : « 100 g de beurre + une noix pour le moule » est du beurre. */
const AJOUT = /\s*\+.*$/
/** Ce qui suit « ou » est une autre façon de faire : « huile d'olive ou beurre » est de l'huile d'olive. */
const AUTRE_FACON = /(?<![\p{L}\d_])ou(?![\p{L}\d_])/iu

/** Normalise les graphies d'une même unité vers celle de la table de conversion. */
function normaliseUnite(u: string): string {
  const t = u.toLowerCase().replace(/\./g, '').replace(/-/g, ' ').trim()
  // Les points ayant été retirés, « c. à s. » est devenu « c à s » et
  // « c. à soupe » est devenu « c à soupe » : les deux doivent passer, et « c-a-soupe » aussi.
  if (new RegExp(`^(?:c|${CUIL})\\s*[àa]\\s*(?:s|soupe)$|^c[àa]?s$`).test(t)) return 'c. à soupe'
  if (new RegExp(`^(?:c|${CUIL})\\s*[àa]\\s*(?:c|caf[ée])$|^c[àa]?c$`).test(t)) return 'c. à café'
  if (/^(gr|gramm?es?)$/.test(t)) return 'g'
  if (/^(kilos?|kilogramm?es?)$/.test(t)) return 'kg'
  if (/^(litres?)$/.test(t)) return 'l'
  if (/^(centilitres?)$/.test(t)) return 'cl'
  if (/^(millilitres?)$/.test(t)) return 'ml'
  if (/^bo[îi]tes?$/.test(t)) return 'boîte'
  if (/^(bocal|bocaux)$/.test(t)) return 'bocal'
  if (/^fl[ûu]tes?$/.test(t)) return 'flûte'
  if (t === 'tran') return 'tranche'
  if (t === 'gou') return 'gousse'
  if (t === 'bou') return 'bouquet'
  return t.replace(/s$/, '').replace(/^pinc(?:[ée]e?)?$/, 'pincée')
           .replace(/^poign[ée]e?$/, 'poignée')
}

/** L'unité connue en tête du reste, la plus longue d'abord : « c. à soupe » avant « c ». */
function uniteEnTete(reste: string): [string, string | null] {
  const mots = reste.split(/\s+/).filter(Boolean)
  const taille = mots.length > 1 && TAILLE.test(mots[0]) ? 1 : 0
  // « Bouquet garni » nomme l'aliment : ce n'est pas un bouquet de « garni ».
  if (/^bouquets?\s+garnis?(?![\p{L}\d_])/iu.test(mots.slice(taille).join(' '))) return [reste, null]
  for (let n = Math.min(4, mots.length - taille); n >= 1; n--) {
    const candidat = mots.slice(taille, taille + n).join(' ').replace(/[,;]$/, '')
    if (MASSE.test(candidat) || VOLUME.test(candidat) || CUILLERE.test(candidat)) {
      return [mots.slice(taille + n).join(' '), normaliseUnite(candidat)]
    }
  }
  return [reste, null]
}

/** « 1 boîte 1/2 de petits pois » : une boîte et demie. Seule une fraction sous un complète un nombre entier. */
function avecFractionApresUnite(qte: number | null, reste: string): [number | null, string] {
  const m = reste.match(/^(\d+\/\d+|[½⅓⅔¼¾⅛])(?:\s+|$)/)
  const part = m === null ? null : nombre(m[1])
  if (m === null || qte === null || !Number.isInteger(qte) || part === null || !(part > 0 && part < 1)) return [qte, reste]
  return [qte + part, reste.slice(m[0].length)]
}

/** « 1 gousse(s) Gousse(s) d'ail » : l'unité redite devant l'aliment n'en fait pas partie. */
function sansUniteRedite(reste: string, unite: string): string {
  const [encore, redite] = uniteEnTete(reste)
  return redite === unite && PREPOSITION.test(encore) ? encore : reste
}

/**
 * Le poids ou le volume d'un contenant, et le reste sans lui quand il précède l'aliment ; entre parenthèses,
 * jamais une autre façon (« ou… »).
 */
function contenu(reste: string): [number, string, string] | null {
  const avant = reste.match(CONTENU_AVANT_L_ALIMENT)
  const mesureAvant = avant && mesure(avant[1], avant[2])
  if (avant && mesureAvant) return [...mesureAvant, reste.slice(avant[0].length)]
  for (const m of reste.matchAll(CONTENU)) {
    const mesuree = mesure(m[1], m[2])
    if (mesuree) return [...mesuree, reste]
  }
  return null
}

/**
 * Le poids écrit d'une seule pièce (« 1 chapon (3 kg) »), et le reste sans lui quand il suit le nom ; un volume ne
 * pèse pas une pièce.
 */
function poidsDeLaPiece(reste: string): [number, string, string] | null {
  for (const m of reste.matchAll(CONTENU)) {
    const mesuree = mesure(m[1], m[2])
    if (mesuree && MASSE.test(mesuree[1])) return [...mesuree, reste]
  }
  for (const m of reste.matchAll(POIDS_APRES_LE_NOM)) {
    const mesuree = mesure(m[1], m[2])
    if (mesuree && MASSE.test(mesuree[1])) {
      return [...mesuree, reste.slice(0, m.index) + reste.slice(m.index + m[0].length)]
    }
  }
  return null
}

function mesure(quantite: string, unite: string): [number, string] | null {
  const qte = nombre(quantite)
  return qte !== null && qte > 0 && (MASSE.test(unite) || VOLUME.test(unite)) ? [qte, normaliseUnite(unite)] : null
}

/** Une ligne comme « Pour la pâte : » n'est pas un ingrédient, c'est un intertitre. */
// « Pour la pâte : » mais aussi « Pour le glaçage » sans deux-points, rencontré
// tel quel dans le corpus.
const SECTION = /^pour\s+(?:la|le|les|l['’])\s*\S/i

/** Précisions de préparation à retirer du nom de l'aliment. */
// `\b` ne connaît que l'ASCII : « haché » s'y couperait en « hach » et « é ».
// L'adverbe se met avant ou après : « finement hachées », « haché finement » (Ricardo). D'où vient l'aliment
// (« toute faite », « du commerce », « fait maison ») ne dit pas lequel, ni combien laissé à la personne (« Sel
// au goût », « selon le goût Poivre et sel » de Jow). Le calibre (« belles ») ne se retire que
// devant l'aliment : la « belle de Fontenay » est une pomme de terre, la « poire belle Hélène » un dessert.
const PREPARATION =
  /(?<![\p{L}\d_])((?:(?:finement|grossi[èe]rement|l[ée]g[èe]rement|fra[îi]chement)\s+)?(?:non\s+)?(?:hach[ée]?e?s?|[ée]minc[ée]e?s?|r[âa]p[ée]e?s?|coup[ée]e?s?(?:\s+en\s+(?:(?:fine?s?|petite?s?|gros(?:ses)?)\s+)?\p{L}+)?|[ée]pluch[ée]e?s?|pel[ée]e?s?|d[ée]taill[ée]e?s?|[ée]queut[ée]e?s?|d[ée]noyaut[ée]e?s?|[ée]gouttt?[ée]e?s?|lav[ée]e?s?|tamis[ée]e?s?|battue?s?|fondue?s?|ramollie?s?|moulue?s?|ti[èe]de|[ée]miett[ée]e?s?|cisel[ée]e?s?|concass[ée]e?s?|effil[ée]e?s?|mond[ée]e?s?|[ée]cal[ée]e?s?|d[ée]soss[ée]e?s?|d[ée]graiss[ée]e?s?|filtr[ée]e?s?|[ée]cras[ée]e?s?|toute?s?\s+(?:faite?s?|pr[êe]te?s?)|du\s+commerce|faite?s?\s+maison|(?:selon\s+(?:le|votre)\s+|au\s+)go[uû]t|[àa]\s+volont[ée]|frais|fra[îi]che?s?|surgel[ée]e?s?|en\s+(?:d[ée]s|rondelles|lamelles|morceaux|tranches|quartiers)|sans\s+(?:la\s+|les\s+)?(?:peau|ar[êe]tes?)|moyen(?:ne)?s?|^(?:belles?|beaux?)(?!\s+de(?![\p{L}\d_]))|extra[\s-]+(?:frais|fra[îi]che?s?)|(?:de\s+)?plein\s+air)(?:\s+(?:finement|grossi[èe]rement|l[ée]g[èe]rement|fra[îi]chement))?)(?![\p{L}\d_])/giu

/**
 * CIQUAL nomme « Crème fraîche », « Fromage frais », « steak haché », des tomates concassées et des amandes
 * mondées : là, le mot fait partie de l'aliment.
 */
const PARTIE_DU_NOM: [RegExp, RegExp][] = [
  [/^(?:frais|fra[îi]che?s?)$/i, /\b(?:cr[èe]mes?|fromages?|ch[èe]vres?|levures?)\s+$/i],
  [/^hach[ée]e?s?$/i, /\b(?:steaks?|viandes?|b(?:oe|œ)ufs?)\s+$/i],
  [/^concass[ée]e?s?$/i, /\btomates?\s+$/i],
  [/^mond[ée]e?s?$/i, /\bamandes?\s+$/i],
]

// `\b` ne connaît que l'ASCII : les bornes de mot se disent à la main, comme pour `PREPARATION`.
const ETATS: [Etat, RegExp][] = ([
  ['cuit', '(?:pr[ée])?cuite?s?|bouillie?s?'],
  ['cru', 'crue?s?'],
  ['sec', 'secs?|s[èe]ches?|s[ée]ch[ée]e?s?|d[ée]shydrat[ée]e?s?|lyophilis[ée]e?s?'],
  ['concentre', 'concentr[ée]e?s?'],
  ['conserve', 'conserves?|bo[îi]tes?|appertis[ée]e?s?'],
  ['egoutte', '[ée]goutt[ée]e?s?'],
  ['vegetal', 'v[ée]g[ée]ta(?:le?s?|ux)'],
] as const).map(([etat, motif]) =>
  [etat, new RegExp(`(?<![\\p{L}\\d_])(?<!\\bnon )(?:${motif})(?![\\p{L}\\d_])`, 'iu')])

/** Ce qui suit « ou » est une autre façon de faire : « 1 boîte de pois chiches (ou 200 g secs) » est en boîte. */
function etats(t: string): Etat[] {
  const ecrit = t.split(AUTRE_FACON)[0]
  return ETATS.filter(([, motif]) => motif.test(ecrit)).map(([etat]) => etat)
}

export function analyser(brut: string): LigneAnalysee {
  // Collée d'une liste, la ligne garde sa puce : « - 2 oeufs », « -3 flûtes de rosé », « • 200 g de farine ».
  const espace = brut.replace(/\s+/g, ' ').trim().replace(/^[-–—•·*]\s*/, '')
  const motMarque = MOT_MARQUE.test(espace)
  const t = espace.replace(MARQUE_DU_PLURIEL, '')

  if ((SECTION.test(t) || /^[^:]{3,40}\s*:\s*$/.test(t)) && !/\d/.test(t)) {
    return { brut, qte: null, unite: null, aliment: t.replace(/:\s*$/, '').trim(),
             forme: 'section', preparation: null, etats: [] }
  }

  // ⚠️ L'ordre des alternatives compte : « 1/2 » doit être tenté AVANT « 1 »,
  // sinon la fraction est tronquée et « 1/2 oignon » vaut 1.
  const NOMBRE = /^(\d+\s*\d+\/\d+|\d+\s*[½⅓⅔¼¾⅛]|\d+\/\d+|[½⅓⅔¼¾⅛]|\d+(?:[.,]\d+)?\s*(?:à|-|ou)\s*\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*/

  let qte: number | null = null
  let unite: string | null = null
  let reste = t

  const mNombre = t.match(NOMBRE)
  const article = t.match(ARTICLE)
  const apresArticle = article ? uniteEnTete(t.slice(article[0].length)) : null
  const quelquesMots = t.match(QUELQUES)
  const quelques = quelquesMots ? uniteEnTete(t.slice(quelquesMots[0].length)) : null
  if (mNombre) {
    qte = nombre(mNombre[1])
    const [apres, lue] = uniteEnTete(t.slice(mNombre[0].length))
    unite = lue
    if (lue === null) {
      reste = apres.replace(PIECES, '')
      const demi = reste.match(DEMI)
      if (demi && qte !== null) {
        qte /= 2
        ;[reste, unite] = uniteEnTete(reste.slice(demi[0].length))
      }
    } else {
      const [complete, suite] = avecFractionApresUnite(qte, apres)
      qte = complete
      reste = sansUniteRedite(suite, lue)
    }
  } else if (apresArticle && apresArticle[1] !== null) {
    qte = 1
    reste = apresArticle[0]
    unite = apresArticle[1]
  } else if (motMarque) {
    // « pincée(s) Sel » : une unité sans nombre ne dit pas combien, mais elle n'est pas l'aliment.
    reste = uniteEnTete(t)[0]
  } else if (quelques && quelques[1] !== null) {
    reste = quelques[0]
  }
  // Pour un contenant ou une pièce, seuls : « 2 boîtes (400 g) » dit-il le poids d'une boîte ou des deux ?
  const pese =
    qte !== 1 ? null : unite === null ? poidsDeLaPiece(reste) : CONTENANTS.has(unite) ? contenu(reste) : null
  if (pese) [qte, unite, reste] = pese
  if (unite !== null) reste = reste.replace(ADJECTIF_D_UNITE, '')
  // « de farine », « d'huile » : la préposition n'appartient pas au nom
  reste = reste.replace(PREPOSITION, '')

  const preparations: string[] = []
  const aliment = reste
    .replace(PREPARATION, (x: string, _: string, debut: number, texte: string) => {
      if (PARTIE_DU_NOM.some(([mot, aliment]) => mot.test(x) && aliment.test(texte.slice(0, debut)))) return x
      preparations.push(x.trim())
      return ''
    })
    .replace(/\([^)]*\)/g, '')       // « (ou 2 rouleaux de pâte) »
    .split(AUTRE_FACON)[0]
    .replace(AJOUT, '')
    .split(PRECISION)[0]
    .replace(MARQUE_DISTRIBUTEUR, '')
    .replace(DESTINATION, '')
    .replace(/[,;]\s*$/, '')
    .replace(/\s+/g, ' ')
    .trim()

  let forme: Forme
  if (qte === null) forme = 'aucune'
  else if (unite && MASSE.test(unite)) forme = 'masse'
  else if (unite && VOLUME.test(unite)) forme = 'volume'
  else if (unite) forme = 'cuillere'
  else forme = 'compte'

  return { brut, qte, unite, aliment: aliment || t, forme,
           preparation: preparations.length ? preparations.join(', ') : null, etats: etats(t) }
}
