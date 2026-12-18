/**
 * Changer ou retirer une ligne du jour (migration 0457, plan Semaine et Frigo W14 ; spec § 6 ; A-7, A-10 ; critère 8).
 *
 * `public.change_une_ligne` change la quantité d'une ligne notée : ses valeurs suivent ses grammes, à partir de la
 * copie gardée par la saisie (jamais de l'aliment du moment), son libellé dit la nouvelle quantité, et le stock ajuste
 * de la différence. `public.retire_une_ligne` retire une ligne : la dernière d'une saisie, ou la part mangée du repas,
 * annule la saisie entière et rend la part ; une part mangée en plus revient seule, avec ses repas d'avant encore
 * libres (0953). Pour soi ou pour l'autre membre du foyer, jusqu'à 7 jours en arrière. `public.donne_les_valeurs`
 * (0790) remplace l'estimation d'une ligne libre par les valeurs que la personne donne (« estimé » → « Je les
 * donne ») : la ligne n'est plus estimée.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée
 * (`popote.maintenant`) : le vendredi 20 novembre 2026 à 21 h (Paris). Les verrous se prouvent entre deux connexions,
 * sur un foyer à eux.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-20T21:00:00+01:00'
const HIER_MIDI = '2026-11-19T13:00:00+01:00'
const AUJOURDHUI = '2026-11-20'
const HIER = '2026-11-19'

let c: pg.Client
let sam: Actor
let voisine: Actor
let lea: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `ligne-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  const profil = { id: u!.user.id, household_id: foyer.householdId, display_name: prenom }
  expect((await db.from('user_profile').insert(profil)).error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('ligne-sam')
  voisine = await makeActor('ligne-voisine')
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string }

async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {},
  client: pg.Client = c) {
  await client.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await client.query('set local role authenticated')
  const { rows: [{ r }] } = await client.query(sql, valeurs)
  await client.query('reset role')
  return r as R
}

type Saisie = Appel & { jour?: string, repas?: string, pour?: string, id?: string }

/** Note un repas comme « Aujourd'hui » le note, pour qui appelle ou pour `pour`. */
async function note(items: unknown[], { jour = HIER, repas = 'dejeuner', pour, id = randomUUID(), ...appel }:
  Saisie = {}, client: pg.Client = c) {
  const r = await comme('select public.note_un_repas_pour($1, $2, $3, $4, $3, $4, null, $5, null) as r',
    [pour ?? appel.qui ?? sam.userId, id, jour, repas, JSON.stringify(items)], appel, client)
  expect(r.status).toBe('ok')
  return r.entry as { id: string, version: number }
}

const change = (ligne: string, version: number, amount: number, unit: string, appel: Appel = {},
  client: pg.Client = c) =>
  comme('select public.change_une_ligne($1, $2, $3, $4, $5, $6) as r',
    [ligne, version, amount, unit, AUJOURDHUI, 'diner'], appel, client)
const donne = (ligne: string, version: number, kcal: number, protein: number, appel: Appel = {},
  client: pg.Client = c) =>
  comme('select public.donne_les_valeurs($1, $2, $3, $4, $5, $6) as r',
    [ligne, version, kcal, protein, AUJOURDHUI, 'diner'], appel, client)
const retire = (ligne: string, version: number, appel: Appel = {}) =>
  comme('select public.retire_une_ligne($1, $2, $3, $4) as r', [ligne, version, AUJOURDHUI, 'diner'], appel)
const jour = (personne: string, day: string) =>
  comme('select public.jour_detail($1, $2) as r', [personne, day])

/** Un refus porte le morceau d'« Aujourd'hui » à jour, comme celui de l'annulation. */
const refus = (status: string) => ({ status, today: expect.objectContaining({ meal_row: expect.anything() }) })

const mange = (aliment: string, amount: number, unit: string) =>
  ({ type: 'food', food_id: aliment, quantity: { amount, unit } })
const libre = (label: string, kcal: number, protein: number, grams: number | null) =>
  ({ type: 'free', label, kcal, protein_g: protein, grams, estimated: true })
const prevue = (p: Part) => ({ type: 'planned_dish', portion_id: p.id })
const choisie = (p: Part) => ({ type: 'chosen_portion', portion_id: p.id, portion_version: p.version })

async function unAliment(label: string, { unite = 'pot', uniteG = 150, kcal = 600, protein = 20,
  foyer = sam.householdId } = {}, client: pg.Client = c) {
  const { rows: [a] } = await client.query(`insert into public.aliment (household_id, label, kcal_100g, protein_100g,
      carb_100g, fat_100g, fiber_100g, unite, unite_g) values ($1, $2, $3, $4, 20, 50, 12, $5, $6) returning id`,
  [foyer, label, kcal, protein, unite, uniteG])
  return a.id as string
}

/** Un produit rangé ; le déclencheur de 0452 le lie à l'aliment du même nom. */
async function unProduit(label: string, quantity: number, unit: string,
  { lieu = 'placard', foyer = sam.householdId } = {}, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.stock_item
      (household_id, label, quantity, unit, location) values ($1, $2, $3, $4, $5) returning id`,
  [foyer, label, quantity, unit, lieu])
  return p.id as string
}

const leStock = async (produit: string) =>
  (await c.query('select quantity::float from public.stock_item where id = $1', [produit])).rows[0]?.quantity

type Part = { id: string, version: number }
/** Une part du frigo ; du congélateur, congelée le 1er novembre. */
async function unePart(label: string, { dueOn = '2026-11-23', location = 'frigo' } = {}) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, frozen_at, due_on, cooked_on)
    values ($1, $2, 300, 600, 40, 3, 40, 22, $3, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $4, '2026-11-17')
    returning id, version`, [sam.householdId, label, location, dueOn])
  return p as Part
}

async function laPart(part: Part) {
  const { rows: [p] } = await c.query(
    'select location, state, version, dish_id, due_on::text as due_on from public.portion where id = $1', [part.id])
  return p as R
}

async function uneCase(personne: string, day: string, meal: string, part: Part) {
  await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5)`, [sam.householdId, personne, day, meal, part.id])
  part.version = (await laPart(part)).version
}

/** Les lignes d'une saisie, dans l'ordre où elles ont été notées. */
const lignesDe = async (entree: { id: string }) => (await c.query(
  'select extra_id from public.meal_entry_line where entry_id = $1 order by item_index', [entree.id])).rows
  .map(r => r.extra_id as string)

/**
 * Deux identifiants de saisie dans l'ordre : dans une même transaction, deux saisies ont la même heure, et la plus
 * récente se départage par son identifiant.
 */
const deuxSaisies = () => [randomUUID(), randomUUID()].sort()

const laSaisie = async (entree: { id: string }) =>
  (await c.query('select cancelled_at, version from public.meal_entry where id = $1', [entree.id])).rows[0] as R

describe('changer la quantité d\'une ligne', () => {
  it('critère 8 : 30 g puis 50 g d\'amandes, les valeurs et les jauges suivent, le placard baisse de 20 g de plus',
    () => dans(async () => {
      const amandes = await unAliment('Amandes')
      const sachet = await unProduit('Amandes', 200, 'g')
      const entree = await note([mange(amandes, 30, 'g')])
      const [ligne] = await lignesDe(entree)
      expect(await leStock(sachet)).toBe(170)

      const r = await change(ligne, 1, 50, 'g')

      expect(r.status).toBe('ok')
      expect(r.line).toEqual({ line_id: ligne, kind: 'food', provenance: 'known_food', label: 'Amandes, 50 g',
        quantity: { amount: 50, unit: 'g' }, kcal: 300, protein_g: 10, estimated: false, values_unknown: false,
        entry_id: entree.id, line_version: 2, editable: true })
      expect(r.gauges).toMatchObject({ energy_kcal: 300, protein_g: 10 })
      expect(r.today).toEqual(expect.objectContaining({ meal_row: expect.anything() }))
      expect(await leStock(sachet)).toBe(150)
      const { rows: [x] } = await c.query(`select grams::float, carb_g::float, fat_g::float, fiber_g::float
        from public.meal_extra where id = $1`, [ligne])
      expect(x).toEqual({ grams: 50, carb_g: 10, fat_g: 25, fiber_g: 6 })
      expect((await jour(sam.userId, HIER)).gauges).toMatchObject({ energy_kcal: 300, protein_g: 10 })
    }))

  it('un compte de pots, ou en grammes : le libellé dit la nouvelle quantité, le frigo suit', () => dans(async () => {
    const skyr = await unAliment('Skyr', { kcal: 80, protein: 10 })
    const pots = await unProduit('Skyr', 4, 'pot', { lieu: 'frigo' })
    const [ligne] = await lignesDe(await note([mange(skyr, 2, 'pot')]))
    expect(await leStock(pots)).toBe(2)

    expect((await change(ligne, 1, 3, 'pot')).line).toMatchObject({ label: 'Skyr × 3 pots',
      quantity: { amount: 3, unit: 'pot' }, kcal: 360, protein_g: 45, line_version: 2 })
    expect(await leStock(pots)).toBe(1)

    expect((await change(ligne, 2, 1, 'pot')).line).toMatchObject({ label: 'Skyr × 1 pot', kcal: 120 })
    expect(await leStock(pots)).toBe(3)

    // En grammes, la ligne ne se prend plus à un frigo qui compte en pots : le pot repris revient, rien n'est pris.
    expect((await change(ligne, 3, 75, 'g')).line).toMatchObject({ label: 'Skyr, 75 g',
      quantity: { amount: 75, unit: 'g' }, kcal: 60, protein_g: 7.5, line_version: 4 })
    expect(await leStock(pots)).toBe(4)
    const { rows: [l] } = await c.query('select unit_g::float from public.meal_entry_line where extra_id = $1',
      [ligne])
    expect(l.unit_g).toBe(1)
  }))

  it('les valeurs suivent la copie de la saisie, jamais l\'aliment corrigé depuis', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')]))
    await c.query('update public.aliment set kcal_100g = 300, protein_100g = 30, label = $2 where id = $1',
      [amandes, 'Amandes grillées'])

    expect((await change(ligne, 1, 60, 'g')).line).toMatchObject({ label: 'Amandes, 60 g', kcal: 360,
      protein_g: 12 })
  }))

  it('une ligne libre pesée : ses valeurs suivent ses grammes, son libellé reste le sien', () => dans(async () => {
    const [soupe] = await lignesDe(await note([libre('Soupe', 300, 12, 400)]))

    expect((await change(soupe, 1, 200, 'g')).line).toMatchObject({ label: 'Soupe', kind: 'free',
      quantity: { amount: 200, unit: 'g' }, kcal: 150, protein_g: 6, estimated: true })
  }))

  it('l\'autre membre du foyer : sa ligne se change aussi', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')], { pour: lea, qui: lea }))

    const r = await change(ligne, 1, 40, 'g')

    expect(r).toMatchObject({ status: 'ok', line: { label: 'Amandes, 40 g', kcal: 240 } })
  }))

  it('une version périmée : rien ne change, la ligne à jour revient', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const sachet = await unProduit('Amandes', 200, 'g')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')]))
    await change(ligne, 1, 40, 'g')

    const r = await change(ligne, 1, 50, 'g')

    expect(r).toEqual({ ...refus('version_perimee'),
      line: expect.objectContaining({ line_id: ligne, label: 'Amandes, 40 g', line_version: 2 }) })
    expect(await leStock(sachet)).toBe(160)
  }))

  it('une unité que la ligne ne connaît pas, ou plus de 5 kg : donnees_invalides', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const [ligne] = await lignesDe(await note([mange(skyr, 2, 'pot')]))

    expect(await change(ligne, 1, 1, 'kg')).toEqual(refus('donnees_invalides'))
    expect(await change(ligne, 1, 1, 'tranche')).toEqual(refus('donnees_invalides'))
    expect(await change(ligne, 1, 34, 'pot')).toEqual(refus('donnees_invalides'))
    expect(await change(ligne, 1, 0, 'g')).toEqual(refus('donnees_invalides'))
    expect((await jour(sam.userId, HIER)).blocks.lunch.lines[0]).toMatchObject({ label: 'Skyr × 2 pots',
      line_version: 1 })
  }))

  it('une part, une ligne sans quantité, une ligne de l\'ancienne appli : ligne_non_modifiable',
    () => dans(async () => {
      const gratin = await unePart('Gratin dauphinois')
      const curry = await unePart('Curry de lentilles')
      await uneCase(sam.userId, HIER, 'dejeuner', gratin)
      const entree = await note([prevue(gratin), libre('Pain', 150, 5, null), choisie(curry)])
      const [pain, curryLigne] = await lignesDe(entree)
      const { rows: [{ id: slot }] } = await c.query(`insert into public.meal_slot
          (household_id, user_profile_id, day, meal, state) values ($1, $2, $3, 'collation', 'prevu') returning id`,
      [sam.householdId, sam.userId, HIER])
      const { rows: [{ id: ancienne }] } = await c.query(`insert into public.meal_extra
          (household_id, meal_slot_id, label, grams, kcal, protein_g) values ($1, $2, 'Pomme', 150, 78, 0.4)
        returning id`, [sam.householdId, slot])

      for (const ligne of [gratin.id, pain, curryLigne, ancienne]) {
        expect(await change(ligne, 1, 100, 'g')).toEqual(refus('ligne_non_modifiable'))
      }
    }))

  it('au-delà de 7 jours, rien ne change : cible_impossible', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')],
      { jour: '2026-11-12', at: '2026-11-12T13:00:00+01:00' }))

    expect(await change(ligne, 1, 50, 'g')).toEqual(refus('cible_impossible'))
    expect(await change(ligne, 1, 50, 'g', { at: '2026-11-19T23:00:00+01:00' })).toMatchObject({ status: 'ok' })
  }))

  it('une ligne d\'un autre foyer ou inconnue : introuvable', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')]))

    expect(await change(ligne, 1, 50, 'g', { qui: voisine.userId })).toEqual(refus('introuvable'))
    expect(await change(randomUUID(), 1, 50, 'g')).toEqual(refus('introuvable'))
  }))
})

describe('donner les vraies valeurs d\'une ligne estimée', () => {
  it('« Je les donne » : les valeurs dites remplacent l\'estimation, la ligne n\'est plus estimée, les jauges suivent',
    () => dans(async () => {
      const entree = await note([libre('Kebab-frites', 950, 35, null)])
      const [kebab] = await lignesDe(entree)

      const r = await donne(kebab, 1, 1120, 41.5)

      expect(r.status).toBe('ok')
      expect(r.line).toEqual({ line_id: kebab, kind: 'free', provenance: 'estimate', label: 'Kebab-frites',
        quantity: null, kcal: 1120, protein_g: 41.5, estimated: false, values_unknown: false, entry_id: entree.id,
        line_version: 2, editable: true })
      expect(r.gauges).toMatchObject({ energy_kcal: 1120, protein_g: 42 })
      expect(r.today).toEqual(expect.objectContaining({ meal_row: expect.anything() }))
      expect((await jour(sam.userId, HIER)).blocks.lunch.lines[0]).toMatchObject({ kcal: 1120, estimated: false })
    }))

  it('une ligne pesée garde ses grammes ; changer ensuite sa quantité fait suivre les valeurs données',
    () => dans(async () => {
      const [soupe] = await lignesDe(await note([libre('Soupe', 300, 12, 400)]))

      expect((await donne(soupe, 1, 240, 10)).line).toMatchObject({ quantity: { amount: 400, unit: 'g' },
        kcal: 240, protein_g: 10, estimated: false, line_version: 2 })
      expect((await change(soupe, 2, 200, 'g')).line).toMatchObject({ kcal: 120, protein_g: 5, estimated: false,
        line_version: 3 })
    }))

  it('se redonnent pour corriger une faute, et pour la ligne de l\'autre membre du foyer', () => dans(async () => {
    const [pizza] = await lignesDe(await note([libre('Pizza', 800, 30, null)], { pour: lea, qui: lea }))

    await donne(pizza, 1, 900, 32)
    expect(await donne(pizza, 2, 850, 31)).toMatchObject({ status: 'ok',
      line: { kcal: 850, protein_g: 31, estimated: false, line_version: 3 } })
  }))

  it('une version périmée : rien ne change, la ligne à jour revient', () => dans(async () => {
    const [kebab] = await lignesDe(await note([libre('Kebab-frites', 950, 35, null)]))
    await donne(kebab, 1, 1000, 40)

    expect(await donne(kebab, 1, 1200, 45)).toEqual({ ...refus('version_perimee'),
      line: expect.objectContaining({ line_id: kebab, kcal: 1000, line_version: 2 }) })
  }))

  it('hors des bornes d\'une ligne libre : donnees_invalides, rien ne change', () => dans(async () => {
    const [kebab] = await lignesDe(await note([libre('Kebab-frites', 950, 35, null)]))

    for (const [kcal, protein] of [[5001, 35], [-1, 35], [950, 500.1], [950, -0.1], [950, 35.25], [950.5, 35]]) {
      expect(await donne(kebab, 1, kcal, protein)).toEqual(refus('donnees_invalides'))
    }
    expect((await jour(sam.userId, HIER)).blocks.lunch.lines[0]).toMatchObject({ kcal: 950, estimated: true,
      line_version: 1 })
  }))

  it('un aliment connu : ses valeurs suivent l\'aliment, valeurs_connues', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')]))

    expect(await donne(ligne, 1, 100, 5)).toEqual(refus('valeurs_connues'))
  }))

  it('une part ou une ligne de l\'ancienne appli : ligne_non_modifiable', () => dans(async () => {
    const gratin = await unePart('Gratin dauphinois')
    const curry = await unePart('Curry de lentilles')
    await uneCase(sam.userId, HIER, 'dejeuner', gratin)
    const [curryLigne] = await lignesDe(await note([prevue(gratin), choisie(curry)]))
    const { rows: [{ id: slot }] } = await c.query(`insert into public.meal_slot
        (household_id, user_profile_id, day, meal, state) values ($1, $2, $3, 'collation', 'prevu') returning id`,
    [sam.householdId, sam.userId, HIER])
    const { rows: [{ id: ancienne }] } = await c.query(`insert into public.meal_extra
        (household_id, meal_slot_id, label, kcal, protein_g) values ($1, $2, 'Pomme', 78, 0.4) returning id`,
    [sam.householdId, slot])

    for (const ligne of [gratin.id, curryLigne, ancienne]) {
      expect(await donne(ligne, 1, 100, 5)).toEqual(refus('ligne_non_modifiable'))
    }
  }))

  it('au-delà de 7 jours : cible_impossible ; d\'un autre foyer ou inconnue : introuvable', () => dans(async () => {
    const [vieille] = await lignesDe(await note([libre('Kebab-frites', 950, 35, null)],
      { jour: '2026-11-12', at: '2026-11-12T13:00:00+01:00' }))
    const [kebab] = await lignesDe(await note([libre('Kebab-frites', 950, 35, null)]))

    expect(await donne(vieille, 1, 1000, 40)).toEqual(refus('cible_impossible'))
    expect(await donne(kebab, 1, 1000, 40, { qui: voisine.userId })).toEqual(refus('introuvable'))
    expect(await donne(randomUUID(), 1, 1000, 40)).toEqual(refus('introuvable'))
  }))

  it('sans foyer : aucun_foyer', () => dans(async () => {
    expect(await donne(randomUUID(), 1, 1000, 40, { qui: randomUUID() })).toEqual({ status: 'aucun_foyer' })
  }))
})

describe('retirer une ligne', () => {
  it('une ligne parmi d\'autres part seule, et le stock revient', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const sachet = await unProduit('Amandes', 200, 'g')
    const entree = await note([libre('Soupe', 300, 12, 400), mange(amandes, 30, 'g')])
    const [soupe, ligne] = await lignesDe(entree)

    const r = await retire(ligne, 1)

    expect(r).toEqual({ status: 'ok', removed: 'line', restored_portion: null, ask_discarded: false, lost_meals: [],
      today: expect.objectContaining({ meal_row: expect.anything() }) })
    expect(await leStock(sachet)).toBe(200)
    expect(await lignesDe(entree)).toEqual([soupe])
    expect(await laSaisie(entree)).toMatchObject({ cancelled_at: null, version: 1 })
    expect((await jour(sam.userId, HIER)).gauges).toMatchObject({ energy_kcal: 300 })
  }))

  it('la seule ligne d\'une saisie : la saisie est annulée, le stock revient', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const sachet = await unProduit('Amandes', 200, 'g')
    const [repas, ensuite] = deuxSaisies()
    await note([libre('Soupe', 300, 12, 400)], { id: repas })
    const dessert = await note([mange(amandes, 30, 'g')], { id: ensuite })
    const [ligne] = await lignesDe(dessert)

    expect(await retire(ligne, 1)).toMatchObject({ status: 'ok', removed: 'entry', restored_portion: null,
      ask_discarded: false })
    expect(await laSaisie(dessert)).toMatchObject({ cancelled_at: expect.any(Date), version: 2 })
    expect(await leStock(sachet)).toBe(200)
  }))

  it('la part mangée du repas : la saisie est annulée, la part revient au frigo et le repas redevient prévu',
    () => dans(async () => {
      const gratin = await unePart('Gratin dauphinois')
      await uneCase(sam.userId, HIER, 'dejeuner', gratin)
      const entree = await note([prevue(gratin)])

      const r = await retire(gratin.id, entree.version)

      const part = await laPart(gratin)
      expect(part.state).toBe('au_frais')
      expect(r).toMatchObject({ status: 'ok', removed: 'entry', ask_discarded: false,
        restored_portion: { portion_id: gratin.id, dish_id: part.dish_id, version: part.version, taken_out: false,
          due_on: part.due_on } })
      expect(await laSaisie(entree)).toMatchObject({ cancelled_at: expect.any(Date) })
      expect((await jour(sam.userId, HIER)).blocks.lunch.meal).toMatchObject({ state: 'planned' })
    }))

  it('une part dont la date est passée depuis revient à jeter : « Tu l\'as jetée ? »', () => dans(async () => {
    const gratin = await unePart('Gratin dauphinois', { dueOn: AUJOURDHUI })
    await uneCase(sam.userId, HIER, 'dejeuner', gratin)
    const entree = await note([prevue(gratin)], { at: HIER_MIDI })

    const r = await retire(gratin.id, entree.version)

    expect(r).toMatchObject({ status: 'ok', removed: 'entry', ask_discarded: true,
      restored_portion: { portion_id: gratin.id } })
  }))

  it('une part mangée en plus revient seule ; annuler ensuite la saisie ne la rend pas deux fois',
    () => dans(async () => {
      const curry = await unePart('Curry de lentilles')
      const entree = await note([libre('Soupe', 300, 12, 400), choisie(curry)])
      const [soupe, curryLigne] = await lignesDe(entree)

      const r = await retire(curryLigne, 1)

      const part = await laPart(curry)
      expect(part.state).toBe('au_frais')
      expect(r).toMatchObject({ status: 'ok', removed: 'line', ask_discarded: false,
        restored_portion: { portion_id: curry.id, version: part.version } })
      expect(await lignesDe(entree)).toEqual([soupe])

      // Mangée ailleurs entre-temps, elle ne revient pas avec l'annulation de la saisie.
      await note([choisie({ id: curry.id, version: part.version })], { repas: 'diner' })
      expect(await comme('select public.annule_une_saisie($1, $2, $3, $4) as r',
        [entree.id, 1, AUJOURDHUI, 'diner'])).toMatchObject({ status: 'ok' })
      expect((await laPart(curry)).state).toBe('mangee')
    }))

  it('une part mangée en plus reprend son repas d\'avant encore libre ; pris depuis, il est dans lost_meals (spec § 10)',
    () => dans(async () => {
      const curry = await unePart('Curry de lentilles')
      const chili = await unePart('Chili')
      const autre = await unePart('Gratin dauphinois')
      await uneCase(lea, '2026-11-22', 'diner', curry)
      await uneCase(sam.userId, '2026-11-22', 'dejeuner', chili)
      const entree = await note([libre('Soupe', 300, 12, 400), choisie(curry), choisie(chili)])
      const [, curryLigne, chiliLigne] = await lignesDe(entree)
      await c.query(`update public.meal_slot set portion_id = $2 where user_profile_id = $1 and day = '2026-11-22'`,
        [sam.userId, autre.id])

      expect(await retire(curryLigne, 1)).toMatchObject({ status: 'ok', removed: 'line', lost_meals: [] })
      expect(await retire(chiliLigne, 1)).toMatchObject({ status: 'ok', removed: 'line',
        lost_meals: [{ day: '2026-11-22', meal: 'lunch', person_id: sam.userId, reason: 'taken' }] })

      const { rows } = await c.query(`select user_profile_id as personne, meal, portion_id from public.meal_slot
        where household_id = $1 and day = '2026-11-22' order by meal`, [sam.householdId])
      expect(rows).toEqual([{ personne: sam.userId, meal: 'dejeuner', portion_id: autre.id },
        { personne: lea, meal: 'diner', portion_id: curry.id }])
    }))

  it('une part du congélateur mangée en plus revient sortie, jamais au congélateur, « à jeter » si sa date est passée',
    () => dans(async () => {
      const curry = await unePart('Curry de lentilles', { dueOn: '2027-01-30', location: 'congelateur' })
      const entree = await note([libre('Soupe', 300, 12, 400), choisie(curry)], { jour: AUJOURDHUI, repas: 'diner' })
      const [, curryLigne] = await lignesDe(entree)

      const r = await retire(curryLigne, 1, { at: '2026-11-24T10:00:00+01:00' })

      // L'écran dit qu'elle reste sortie, et jusqu'à quand, plutôt qu'« elle revient où elle était ».
      const part = await laPart(curry)
      expect(part).toMatchObject({ location: 'frigo', state: 'decongelee' })
      expect(r).toMatchObject({ status: 'ok', removed: 'line', ask_discarded: true,
        restored_portion: { portion_id: curry.id, taken_out: true, due_on: part.due_on } })
    }))

  it('sous un dessert noté après : saisie_non_derniere, rien ne change', () => dans(async () => {
    const gratin = await unePart('Gratin dauphinois')
    await uneCase(sam.userId, HIER, 'dejeuner', gratin)
    const [repas, ensuite] = deuxSaisies()
    const entree = await note([prevue(gratin)], { id: repas })
    await note([libre('Yaourt', 90, 4, 125)], { id: ensuite })

    expect(await retire(gratin.id, entree.version)).toEqual(refus('saisie_non_derniere'))
    expect((await laPart(gratin)).state).toBe('mangee')
  }))

  it('une version périmée : saisie_perimee', () => dans(async () => {
    const amandes = await unAliment('Amandes')
    const [ligne] = await lignesDe(await note([mange(amandes, 30, 'g')]))
    await change(ligne, 1, 40, 'g')

    expect(await retire(ligne, 1)).toEqual(refus('saisie_perimee'))
    expect(await retire(ligne, 2)).toMatchObject({ status: 'ok' })
  }))

  it('la ligne de l\'autre membre se retire ; d\'un autre foyer, introuvable ; trop ancienne, cible_impossible',
    () => dans(async () => {
      const amandes = await unAliment('Amandes')
      const [sienne] = await lignesDe(await note([mange(amandes, 30, 'g')], { pour: lea, qui: lea }))
      const [ancienne] = await lignesDe(await note([mange(amandes, 30, 'g')],
        { jour: '2026-11-12', at: '2026-11-12T13:00:00+01:00' }))

      expect(await retire(sienne, 1, { qui: voisine.userId })).toEqual(refus('introuvable'))
      expect(await retire(ancienne, 1)).toEqual(refus('cible_impossible'))
      expect(await retire(sienne, 1)).toMatchObject({ status: 'ok', removed: 'entry' })
    }))

  it('une ligne de l\'ancienne appli : ligne_non_modifiable', () => dans(async () => {
    const { rows: [{ id: slot }] } = await c.query(`insert into public.meal_slot
        (household_id, user_profile_id, day, meal, state) values ($1, $2, $3, 'collation', 'prevu') returning id`,
    [sam.householdId, sam.userId, HIER])
    const { rows: [{ id: ancienne }] } = await c.query(`insert into public.meal_extra
        (household_id, meal_slot_id, label, kcal, protein_g) values ($1, $2, 'Pomme', 78, 0.4) returning id`,
    [sam.householdId, slot])

    expect(await retire(ancienne, 1)).toEqual(refus('ligne_non_modifiable'))
  }))
})

describe('deux téléphones changent la même ligne', () => {
  let s: Actor
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('ligne-verrous')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  afterEach(async () => {
    await proprio.query('delete from public.meal_slot where household_id = $1', [s.householdId])
    await proprio.query('delete from public.meal_entry where household_id = $1', [s.householdId])
    await proprio.query('delete from public.stock_item where household_id = $1', [s.householdId])
    await proprio.query('delete from public.aliment where household_id = $1', [s.householdId])
  })

  it('le second attend, puis trouve la ligne changée : version_perimee', async () => {
    const a = await connexion()
    const b = await connexion()
    ouvertes.push(a, b)
    try {
      const amandes = await unAliment('Amandes', { foyer: s.householdId }, proprio)
      const sachet = await unProduit('Amandes', 200, 'g', { foyer: s.householdId }, proprio)
      await proprio.query('begin')
      const entree = await note([mange(amandes, 30, 'g')], { qui: s.userId }, proprio)
      await proprio.query('commit')
      const { rows: [{ extra_id: ligne }] } = await proprio.query(
        'select extra_id from public.meal_entry_line where entry_id = $1', [entree.id])

      await a.query('begin')
      expect(await change(ligne, 1, 50, 'g', { qui: s.userId }, a)).toMatchObject({ status: 'ok' })
      await b.query('begin')
      const attente = suivie(change(ligne, 1, 80, 'g', { qui: s.userId }, b))
      await attends(300)
      expect(attente.fini).toBe(false)
      await a.query('commit')
      expect(await attente.p).toMatchObject({ status: 'version_perimee', line: { line_version: 2 } })
      await b.query('commit')
      const { rows: [p] } = await proprio.query('select quantity::float from public.stock_item where id = $1',
        [sachet])
      expect(p.quantity).toBe(150)
    } finally {
      await a.query('rollback').catch(() => {})
      await b.query('rollback').catch(() => {})
    }
  })

  it('l\'un change la quantité, l\'autre donne les valeurs : le second attend, puis version_perimee', async () => {
    const a = await connexion()
    const b = await connexion()
    ouvertes.push(a, b)
    try {
      await proprio.query('begin')
      const entree = await note([libre('Soupe', 300, 12, 400)], { qui: s.userId }, proprio)
      await proprio.query('commit')
      const { rows: [{ extra_id: ligne }] } = await proprio.query(
        'select extra_id from public.meal_entry_line where entry_id = $1', [entree.id])

      await a.query('begin')
      expect(await change(ligne, 1, 200, 'g', { qui: s.userId }, a)).toMatchObject({ status: 'ok' })
      await b.query('begin')
      const attente = suivie(donne(ligne, 1, 240, 10, { qui: s.userId }, b))
      await attends(300)
      expect(attente.fini).toBe(false)
      await a.query('commit')
      expect(await attente.p).toMatchObject({ status: 'version_perimee',
        line: { kcal: 150, estimated: true, line_version: 2 } })
    } finally {
      await a.query('rollback').catch(() => {})
      await b.query('rollback').catch(() => {})
    }
  })
})
