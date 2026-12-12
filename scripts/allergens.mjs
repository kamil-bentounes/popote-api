#!/usr/bin/env node
/**
 * Les allergènes des aliments CIQUAL, déduits de leur nom et de leur sous-groupe par les règles de
 * `seed/allergens.json` : CIQUAL ne les donne pas.
 *
 * Un aliment simple (une pomme, un beurre) contient ce que son sous-groupe et son nom disent. Un aliment composé (un
 * plat, une sauce, un gâteau) peut contenir n'importe quoi : tout allergène qu'il ne contient pas sûrement y est
 * invérifiable. Un sous-groupe que les règles ne citent pas vaut composé, pour qu'un oubli bloque au lieu de laisser
 * passer.
 *
 *   npm run allergens:report    réécrit docs/allergenes.md, la liste que relit un humain
 */
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

/** L'ordre du domaine (`domain/allergens.py`) ; la base admet exactement ces codes. */
export const ALLERGENS = [
  'peanut', 'tree_nut', 'milk', 'egg', 'gluten', 'fish', 'shellfish',
  'soy', 'sesame', 'mustard', 'celery', 'lupin', 'mollusc', 'sulphite',
]
const KINDS = ['simple', 'composite']
const REPORT_PATH = new URL('../docs/allergenes.md', import.meta.url)

/** Les règles s'écrivent sans accents ni ligatures, en minuscules : « Œuf » se lit « oeuf ». */
function normalize(name) {
  return name.toLowerCase()
    .replaceAll('œ', 'oe').replaceAll('æ', 'ae').replaceAll('’', "'")
    .normalize('NFD').replace(/\p{M}/gu, '')
}

const patterns = sources => sources.map(source => new RegExp(source, 'u'))
const matchesAny = (compiled, name) => compiled.some(pattern => pattern.test(name))

function checkAllergens(allergens, where) {
  for (const allergen of allergens) {
    if (!ALLERGENS.includes(allergen)) throw new Error(`${where} : allergène inconnu « ${allergen} »`)
  }
}

export function compileRules(raw) {
  const subgroups = new Map(Object.entries(raw.subgroups).map(([subgroup, entry]) => {
    if (!KINDS.includes(entry.kind)) throw new Error(`${subgroup} : nature inconnue « ${entry.kind} »`)
    checkAllergens([...entry.contains ?? [], ...entry.unverifiable ?? []], subgroup)
    return [subgroup, {
      kind: entry.kind,
      contains: entry.contains ?? [],
      unverifiable: entry.unverifiable ?? [],
      except: patterns(entry.except ?? []),
    }]
  }))
  const keywords = raw.keywords.map(rule => {
    checkAllergens([rule.allergen], 'mots-clés')
    return {
      allergen: rule.allergen,
      contains: patterns(rule.contains ?? []),
      unverifiable: patterns(rule.unverifiable ?? []),
      except: patterns(rule.except ?? []),
      subgroups: rule.subgroups ? new Set(rule.subgroups) : null,
    }
  })
  return {
    compositeNames: patterns(raw.composite_names),
    simpleNames: patterns(raw.simple_names),
    subgroups,
    keywords,
  }
}

export function readRules() {
  return compileRules(JSON.parse(readFileSync(new URL('../seed/allergens.json', import.meta.url), 'utf8')))
}

export function readCiqualFoods() {
  return JSON.parse(readFileSync(new URL('../seed/ciqual.json', import.meta.url), 'utf8'))
    .map(food => ({ code: food.code, name: food.nom, subgroup: food.sous_groupe }))
}

function kindOf(food, rules) {
  const name = normalize(food.name)
  if (matchesAny(rules.compositeNames, name)) return 'composite'
  if (matchesAny(rules.simpleNames, name)) return 'simple'
  return rules.subgroups.get(food.subgroup)?.kind ?? 'composite'
}

/** `{ contains, unverifiable }`, disjoints, dans l'ordre de `ALLERGENS` : la ligne de `food_allergen`. */
export function allergensOf(food, rules) {
  const name = normalize(food.name)
  const contains = new Set()
  const unverifiable = new Set()

  const subgroup = rules.subgroups.get(food.subgroup)
  if (subgroup) {
    if (!matchesAny(subgroup.except, name)) subgroup.contains.forEach(allergen => contains.add(allergen))
    subgroup.unverifiable.forEach(allergen => unverifiable.add(allergen))
  }
  for (const rule of rules.keywords) {
    if (rule.subgroups && !rule.subgroups.has(food.subgroup)) continue
    if (matchesAny(rule.except, name)) continue
    if (matchesAny(rule.contains, name)) contains.add(rule.allergen)
    if (matchesAny(rule.unverifiable, name)) unverifiable.add(rule.allergen)
  }
  if (kindOf(food, rules) === 'composite') ALLERGENS.forEach(allergen => unverifiable.add(allergen))

  return {
    contains: ALLERGENS.filter(allergen => contains.has(allergen)),
    unverifiable: ALLERGENS.filter(allergen => unverifiable.has(allergen) && !contains.has(allergen)),
  }
}

const byName = (left, right) => left.localeCompare(right, 'fr')

export function buildReport(foods, rules) {
  const rows = foods.map(food => ({ ...food, kind: kindOf(food, rules), ...allergensOf(food, rules) }))
  const subgroupLabel = subgroup => subgroup ?? '(sans sous-groupe)'

  const coverage = ALLERGENS.map(allergen => {
    const contains = rows.filter(row => row.contains.includes(allergen)).length
    const unverifiable = rows.filter(row => row.unverifiable.includes(allergen)).length
    return `| ${allergen} | ${contains} | ${unverifiable} | ${rows.length - contains - unverifiable} |`
  })

  const subgroups = [...new Set(rows.map(row => subgroupLabel(row.subgroup)))].sort(byName)
  const perSubgroup = subgroups.map(label => {
    const members = rows.filter(row => subgroupLabel(row.subgroup) === label)
    const composite = members.filter(row => row.kind === 'composite').length
    return `| ${label} | ${members.length} | ${members.length - composite} | ${composite} |`
  })

  const unflagged = subgroups.flatMap(label => {
    const names = rows
      .filter(row => subgroupLabel(row.subgroup) === label && row.contains.length + row.unverifiable.length === 0)
      .map(row => row.name)
      .sort(byName)
    return names.length ? [`- **${label}** (${names.length}) : ${names.join(' ; ')}`] : []
  })

  return `# Allergènes des aliments CIQUAL

Généré par \`npm run allergens:report\` depuis \`seed/allergens.json\` : ne pas modifier à la main.
Les règles lisent le nom et le sous-groupe d'un aliment ; tant qu'un humain ne les a pas relues, le filtre des
allergies ne s'appuie pas sur elles.

## Couverture

${rows.length} aliments. « Invérifiable » : les règles ne peuvent pas garantir l'absence.

| Allergène | Contient | Invérifiable | Absent |
|---|---|---|---|
${coverage.join('\n')}

## Nature par sous-groupe

Un aliment composé est invérifiable pour tout allergène qu'il ne contient pas sûrement.

| Sous-groupe | Aliments | Simples | Composés |
|---|---|---|---|
${perSubgroup.join('\n')}

## À relire : aliments simples sans aucun allergène

Ces aliments passent tout filtre d'allergie. Un nom qui cache un allergène doit gagner une règle.

${unflagged.join('\n')}
`
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  writeFileSync(REPORT_PATH, buildReport(readCiqualFoods(), readRules()))
  console.log(`Écrit : ${fileURLToPath(REPORT_PATH)}`)
}
