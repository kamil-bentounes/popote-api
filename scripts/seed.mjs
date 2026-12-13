#!/usr/bin/env node
/**
 * Charge les référentiels (lot 0a-2) : CIQUAL et les tables de conversion.
 *
 * Idempotent : rejouable sans effet de bord, tout passe par des upsert.
 * Écrit dans la classe A, donc exige la clé de service.
 *
 *   node scripts/seed.mjs                  # base locale (.env)
 *   node scripts/seed.mjs --prod           # production (.env.production + clé passée)
 *
 * Attribution CIQUAL : ANSES-CIQUAL, Licence Ouverte Etalab.
 */
import { createClient } from '@supabase/supabase-js'
import { readFileSync } from 'node:fs'
import { config } from 'dotenv'
import { allergensOf, readCiqualFoods, readRules } from './allergens.mjs'

const prod = process.argv.includes('--prod')
// `override: true` est indispensable : vite-node charge `.env` de lui-même
// avant que ce script démarre, et dotenv n'écrase pas ce qui existe déjà —
// `--prod` visait donc la base LOCALE avec la clé de PRODUCTION.
config({ path: prod ? '.env.production' : '.env', override: true })

const API = process.env.VITE_SUPABASE_URL
const KEY = process.env.SUPABASE_SERVICE_ROLE_KEY
if (!API || !KEY) {
  console.error('Il manque VITE_SUPABASE_URL ou SUPABASE_SERVICE_ROLE_KEY.')
  process.exit(1)
}
const db = createClient(API, KEY, { auth: { persistSession: false } })
const lire = f => JSON.parse(readFileSync(new URL(`../seed/${f}`, import.meta.url), 'utf8'))

/** Upsert par lots : PostgREST cale au-delà de quelques milliers de lignes. */
async function charger(table, lignes, onConflict, taille = 500) {
  for (let i = 0; i < lignes.length; i += taille) {
    const { error } = await db.from(table).upsert(lignes.slice(i, i + taille), { onConflict })
    if (error) throw new Error(`${table} : ${error.message}`)
  }
  console.log(`  ${table.padEnd(20)} ${String(lignes.length).padStart(5)} lignes`)
}

const c = lire('conversions.json')
console.log(`\nCible : ${API}\n`)

await charger('appliance_catalog', c.appliance_catalog, 'code')

const aliments = lire('ciqual.json').map(a => ({
  source: 'ciqual',
  source_code: a.code,
  name: a.nom,
  state: a.etat,
  ciqual_group: a.groupe,
  ciqual_subgroup: a.sous_groupe,
  nutrients: a.nutriments,
}))
await charger('food', aliments, 'source,source_code')

await charger('unit_conversion',     c.unit_conversion,     'unit_label,ciqual_subgroup')
await charger('typical_quantity',    c.typical_quantity,    'ciqual_subgroup')
await charger('default_temperature', c.default_temperature, 'preparation')
await charger('non_action_pattern',
  c.non_action.motifs.map(m => ({ pattern: m })), 'pattern')
await charger('default_duration',    c.default_duration,    'verb,appliance_type')
// Les alias vivaient dans ce fichier seulement, donc hors de portée d'une Edge
// Function — qui ne lit pas de fichier. Ils entrent au référentiel avec le reste.
await charger('verbe_alias',
  Object.entries(c.verbe_alias.alias).map(([depuis, vers]) => ({ depuis, vers })),
  'depuis')

// Le catalogue du bouton « Compléter ma liste » (D43). La position garde
// l'ordre de la liste écrite à la main : elle vaut mieux que l'alphabétique,
// qui séparerait « Éponges » de « Éponge grattante ».
await charger('suggested_item',
  Object.entries(c.suggested_item.categories).flatMap(([category, labels]) =>
    labels.map((label, position) => ({ category, label, position }))),
  'category,label')

// Densités et poids unitaires pointent sur un aliment : on résout le code
// CIQUAL en identifiant, une fois pour les deux.
const codes = [...c.density, ...c.unit_weight].map(d => d.ciqual_code)
const { data: refs, error } = await db.from('food')
  .select('id, source_code').eq('source', 'ciqual').in('source_code', codes)
if (error) throw error
const parCode = Object.fromEntries(refs.map(f => [f.source_code, f.id]))

const densites = c.density
  .filter(d => parCode[d.ciqual_code])
  .map(d => ({ food_id: parCode[d.ciqual_code], grams_per_ml: d.grams_per_ml }))
await charger('density', densites, 'food_id')
if (densites.length < c.density.length)
  console.warn(`  ⚠️  ${c.density.length - densites.length} densité(s) sans aliment correspondant`)

// Les poids unitaires de référence (§5.2.1). Sans eux, « 2 oignons » ne se
// convertit pas en grammes, et la moitié des recettes n'a pas de macros. Ce
// sont des ordres de grandeur : la pesée du foyer les remplace dès trois
// observations, sur SES oignons plutôt que sur une médiane américaine.
const poids = c.unit_weight
  .filter(u => parCode[u.ciqual_code])
  .map(u => ({ food_id: parCode[u.ciqual_code], label: u.label,
               grams: u.grams, confidence: u.confidence, source: 'usda' }))
await charger('unit_weight', poids, 'food_id,label')
if (poids.length < c.unit_weight.length) {
  const manquants = c.unit_weight.filter(u => !parCode[u.ciqual_code]).map(u => u.label)
  console.warn(`  ⚠️  ${manquants.length} poids sans aliment : ${manquants.join(', ')}`)
}

// Le rendement de cuisson, pour le poids cuit estimé du dressage : un
// sous-groupe donne la règle, un code l'emporte sur elle.
const rendements = new Map(aliments
  .flatMap(a => c.cooking_yield.par_sous_groupe
    .filter(r => r.ciqual_subgroup === a.ciqual_subgroup && r.etat === a.state)
    .map(r => [a.source_code, r.factor])))
for (const r of c.cooking_yield.par_code) rendements.set(r.ciqual_code, r.factor)
const { data: cuits, error: erreurDesCuits } = await db.from('food')
  .select('id, source_code').eq('source', 'ciqual').in('source_code', [...rendements.keys()])
if (erreurDesCuits) throw erreurDesCuits
await charger('food_yield_factor',
  cuits.map(f => ({ food_id: f.id, factor: rendements.get(f.source_code) })), 'food_id')
if (cuits.length < rendements.size)
  console.warn(`  ⚠️  ${rendements.size - cuits.length} rendement(s) sans aliment correspondant`)

// Les allergènes déduits des noms (scripts/allergens.mjs). Tous les aliments CIQUAL sont relus : PostgREST
// rend au plus 1000 lignes par requête, d'où la pagination.
const foodIdByCode = {}
for (let start = 0; ; start += 1000) {
  const { data, error } = await db.from('food').select('id, source_code').eq('source', 'ciqual')
    .order('id').range(start, start + 999)
  if (error) throw error
  for (const food of data) foodIdByCode[food.source_code] = food.id
  if (data.length < 1000) break
}
const allergenRules = readRules()
await charger('food_allergen',
  readCiqualFoods().map(food => ({ food_id: foodIdByCode[food.code], ...allergensOf(food, allergenRules) })),
  'food_id')
// Le rendement de cuisson, pour le poids cuit estimé du dressage : un
// sous-groupe donne la règle, un code l'emporte sur elle.
const rendements = new Map(aliments
  .flatMap(a => c.cooking_yield.par_sous_groupe
    .filter(r => r.ciqual_subgroup === a.ciqual_subgroup && r.etat === a.state)
    .map(r => [a.source_code, r.factor])))
for (const r of c.cooking_yield.par_code) rendements.set(r.ciqual_code, r.factor)
const { data: cuits, error: erreurDesCuits } = await db.from('food')
  .select('id, source_code').eq('source', 'ciqual').in('source_code', [...rendements.keys()])
if (erreurDesCuits) throw erreurDesCuits
await charger('food_yield_factor',
  cuits.map(f => ({ food_id: f.id, factor: rendements.get(f.source_code) })), 'food_id')
if (cuits.length < rendements.size)
  console.warn(`  ⚠️  ${rendements.size - cuits.length} rendement(s) sans aliment correspondant`)

console.log('\nTerminé.\n')
