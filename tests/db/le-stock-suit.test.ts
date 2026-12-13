/**
 * Le stock suit la saisie (plan Semaine et Frigo, W16c ; A-10 ; spec § 4.7, critère 19).
 * Une ligne `food` notée par `private.ecrit_un_repas` prend sa quantité aux produits du même aliment, dans les trois
 * lieux, la date la plus proche d'abord ; dans la même unité, par la conversion entre g et kg ou entre ml, cl et l, ou
 * par le poids de l'aliment vers un stock en grammes ; sinon « Je n'ai pas touché au stock. ». Le stock ne descend
 * jamais sous zéro et ne bloque jamais la saisie. `meal_line_stock` garde ce qui a été pris ; annuler la saisie le
 * rend.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris). Les verrous se prouvent entre deux connexions, sur des foyers à eux.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-20T10:00:00+01:00'
const AUJOURDHUI = '2026-11-20'
const HIER = '2026-11-19'

let c: pg.Client
let sam: Actor
let lea: string
const ouvertes: pg.Client[] = []

/** Un second membre dans le foyer de `a`. */
async function sonConjoint(a: Actor, nom: string) {
  const autre = await makeActor(nom)
  expect((await admin().from('user_profile').update({ household_id: a.householdId }).eq('id', autre.userId)).error)
    .toBeNull()
  return autre.userId
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('stock-suit-sam')
  lea = await sonConjoint(sam, 'stock-suit-lea')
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

type Saisie = Appel & { entree?: string, jour?: string, repas?: string, pour?: string }

/** Note un repas comme « Aujourd'hui » le note, pour qui appelle ou pour `pour`. */
const note = (items: unknown[], { entree = randomUUID(), jour = AUJOURDHUI, repas = 'dejeuner', pour, ...appel }: Saisie = {},
  client: pg.Client = c) =>
  comme('select public.note_un_repas_pour($1, $2, $3, $4, $3, $4, null, $5, null) as r',
    [pour ?? appel.qui ?? sam.userId, entree, jour, repas, JSON.stringify(items)], appel, client)

const annule = (entree: { id: string, version: number }, appel: Appel = {}) =>
  comme('select public.annule_une_saisie($1, $2, $3, $4) as r', [entree.id, entree.version, AUJOURDHUI, 'dejeuner'],
    appel)

const mange = (aliment: string, amount: number, unit: string) =>
  ({ type: 'food', food_id: aliment, quantity: { amount, unit } })

async function unAliment(label: string, unite = 'pot', uniteG = 150, foyer = sam.householdId,
  client: pg.Client = c) {
  const { rows: [a] } = await client.query(`insert into public.aliment (household_id, label, kcal_100g, protein_100g,
      unite, unite_g) values ($1, $2, 80, 10, $3, $4) returning id`, [foyer, label, unite, uniteG])
  return a.id as string
}

/** Un produit rangé ; le déclencheur de 0452 le lie à l'aliment du même nom. */
async function unProduit(label: string, quantity: number | null, unit: string | null,
  { lieu = 'frigo', date = null as string | null, foyer = sam.householdId } = {}, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.stock_item
      (household_id, label, quantity, unit, location, frozen_at, expires_at)
    values ($1, $2, $3, $4, $5, case when $5 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end, $6)
    returning id, version, aliment_id`, [foyer, label, quantity, unit, lieu, date])
  return p as { id: string, version: number, aliment_id: string | null }
}

async function leProduit(id: string, client: pg.Client = c) {
  const { rows } = await client.query(`select quantity::float, unit, version from public.stock_item where id = $1`, [id])
  return rows[0] as R | undefined
}

async function lesPrises(foyer = sam.householdId) {
  const { rows } = await c.query(`select product_id, person_id, taken::float, emptied, product
    from public.meal_line_stock where household_id = $1 order by created_at, product_id`, [foyer])
  return rows
}

const suivi = (index: number, ...products: R[]) => ({ index, outcome: 'followed', products })
const pris = (p: { id: string }, label: string, place: string, unit: string, before: number, after: number) =>
  ({ product_id: p.id, label, place, unit, before, after })

describe('le stock suit la saisie', () => {
  it('critère 19 : un pot de skyr noté, il en reste 3 ; la saisie et sa ligne sont celles de toujours', () =>
    dans(async () => {
      const skyr = await unAliment('Skyr')
      const pots = await unProduit('Skyr', 4, 'pot')
      expect(pots.aliment_id).toBe(skyr)

      const r = await note([mange(skyr, 1, 'pot')])

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', lines: [{ index: 0, result: 'noted', kcal: 120 }] })
      expect(r.pantry).toEqual({ outcome: 'followed', lines: [suivi(0, pris(pots, 'Skyr', 'fridge', 'pot', 4, 3))] })
      expect(await leProduit(pots.id)).toEqual({ quantity: 3, unit: 'pot', version: 2 })
      expect(await lesPrises()).toEqual([{ product_id: pots.id, person_id: sam.userId, taken: 1, emptied: false,
        product: expect.objectContaining({ id: pots.id, quantity: 4, unit: 'pot', version: 1 }) }])
    }))

  it('à zéro la ligne part et la saisie passe quand même, jamais sous zéro', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pot = await unProduit('Skyr', 1, 'pot')

    const r = await note([mange(skyr, 3, 'pot')])

    expect(r).toMatchObject({ status: 'ok', lines: [{ kcal: 360 }] })
    expect(r.pantry).toEqual({ outcome: 'followed', lines: [suivi(0, pris(pot, 'Skyr', 'fridge', 'pot', 1, 0))] })
    expect(await leProduit(pot.id)).toBeUndefined()
    expect(await lesPrises()).toMatchObject([{ product_id: pot.id, taken: 1, emptied: true }])
  }))

  it('le riz du placard baisse de la même façon : en grammes, en kilos, ou par le poids de son unité', () =>
    dans(async () => {
      const riz = await unAliment('Riz', 'bol', 150)
      const sac = await unProduit('Riz', 500, 'g', { lieu: 'placard' })
      expect((await note([mange(riz, 80, 'g')])).pantry).toEqual({ outcome: 'followed',
        lines: [suivi(0, pris(sac, 'Riz', 'pantry', 'g', 500, 420))] })
      expect((await note([mange(riz, 2, 'bol')], { repas: 'diner' })).pantry.lines[0].products[0]).toMatchObject({
        before: 420, after: 120 })

      const pates = await unAliment('Pâtes', 'assiette', 125)
      const kilo = await unProduit('Pâtes', 1, 'kg', { lieu: 'placard' })
      expect((await note([mange(pates, 250, 'g')], { jour: HIER })).pantry.lines[0].products).toEqual([
        pris(kilo, 'Pâtes', 'pantry', 'kg', 1, 0.75)])
      expect(await leProduit(kilo.id)).toMatchObject({ quantity: 0.75, unit: 'kg' })
    }))

  it('ce qui reste à prendre passe au produit suivant, par le poids d\'une ligne comptée en bols', () =>
    dans(async () => {
      const riz = await unAliment('Riz', 'bol', 150)
      const sachet = await unProduit('Riz', 0.1, 'kg', { lieu: 'placard', date: '2026-12-01T00:00+01:00' })
      const sac = await unProduit('Riz', 500, 'g', { lieu: 'placard' })
      expect((await note([mange(riz, 2, 'bol')])).pantry.lines[0].products).toEqual([
        pris(sachet, 'Riz', 'pantry', 'kg', 0.1, 0), pris(sac, 'Riz', 'pantry', 'g', 500, 300)])
    }))

  it('entre ml, cl et l, et une unité dite au pluriel ou en majuscules', () => dans(async () => {
    const lait = await unAliment('Lait', 'cl', 10)
    const brique = await unProduit('Lait', 1, 'l')
    expect((await note([mange(lait, 20, 'cl')])).pantry.lines[0].products).toEqual([
      pris(brique, 'Lait', 'fridge', 'l', 1, 0.8)])

    const oeufs = await unAliment('Œufs', 'œuf', 60)
    const boite = await unProduit('Œufs', 6, ' Œufs ')
    expect((await note([mange(oeufs, 2, 'œuf')], { repas: 'diner' })).pantry.lines[0].products[0]).toMatchObject({
      product_id: boite.id, before: 6, after: 4 })
  }))

  it('deux lignes du même produit : la date la plus proche baisse d\'abord, puis la suivante, dans les trois lieux', () =>
    dans(async () => {
      const skyr = await unAliment('Skyr')
      const gele = await unProduit('Skyr', 3, 'pot', { lieu: 'congelateur', date: '2027-01-30T12:00Z' })
      const sansDate = await unProduit('Skyr', 5, 'pot', { lieu: 'placard' })
      const proche = await unProduit('Skyr', 1, 'pot', { date: '2026-11-22T00:00+01:00' })

      const r = await note([mange(skyr, 2, 'pot')])

      expect(r.pantry.lines).toEqual([suivi(0, pris(proche, 'Skyr', 'fridge', 'pot', 1, 0),
        pris(gele, 'Skyr', 'freezer', 'pot', 3, 2))])
      expect(await leProduit(proche.id)).toBeUndefined()
      expect(await leProduit(gele.id)).toMatchObject({ quantity: 2 })
      expect(await leProduit(sansDate.id)).toMatchObject({ quantity: 5, version: 1 })
    }))

  it('unités qui ne se convertissent pas : « Je n\'ai pas touché au stock. », la saisie passe', () => dans(async () => {
    const skyr = await unAliment('Skyr', 'pot', 125)
    const paquet = await unProduit('Skyr', 2, 'paquet')
    const r = await note([mange(skyr, 1, 'pot')])
    expect(r).toMatchObject({ status: 'ok', lines: [{ result: 'noted' }] })
    expect(r.pantry).toEqual({ outcome: 'untouched', lines: [{ index: 0, outcome: 'untouched', products: [] }] })

    // Des grammes ne se comptent pas en pots : la conversion ne va que vers un stock en grammes.
    const pots = await unProduit('Skyr', 4, 'pot')
    expect((await note([mange(skyr, 125, 'g')], { repas: 'diner' })).pantry.outcome).toBe('untouched')
    expect(await leProduit(paquet.id)).toMatchObject({ quantity: 2, version: 1 })
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 4, version: 1 })
    expect(await lesPrises()).toEqual([])
  }))

  it('une ligne suivie et une autre non : chacune le dit, la réponse dit qu\'une n\'a pas été touchée', () =>
    dans(async () => {
      const skyr = await unAliment('Skyr')
      const cafe = await unAliment('Café', 'tasse', 7)
      const pots = await unProduit('Skyr', 4, 'pot')
      await unProduit('Café', 2, 'paquet', { lieu: 'placard' })
      const r = await note([mange(cafe, 1, 'tasse'), mange(skyr, 1, 'pot')])
      expect(r.pantry).toEqual({ outcome: 'untouched', lines: [{ index: 0, outcome: 'untouched', products: [] },
        suivi(1, pris(pots, 'Skyr', 'fridge', 'pot', 4, 3))] })
    }))

  it('rien à suivre : aucun produit de cet aliment, un produit sans quantité, une ligne libre ou d\'un autre foyer', () =>
    dans(async () => {
      const voisin = await makeActor('stock-suit-voisin')
      const skyr = await unAliment('Skyr')
      const huile = await unAliment('Huile d\'olive', 'cuillère', 10)
      const flacon = await unProduit('Huile d\'olive', null, null, { lieu: 'placard' })
      const ailleurs = await unProduit('Skyr', 4, 'pot', { foyer: voisin.householdId })
      await unAliment('Skyr', 'pot', 150, voisin.householdId)

      const r = await note([mange(skyr, 1, 'pot'), mange(huile, 1, 'cuillère'),
        { type: 'free', label: 'Skyr', kcal: 100, protein_g: 10, grams: 150, estimated: true }])

      expect(r.pantry).toEqual({ outcome: 'none', lines: [] })
      expect(await leProduit(flacon.id)).toMatchObject({ quantity: null, version: 1 })
      expect(await leProduit(ailleurs.id)).toMatchObject({ quantity: 4, version: 1 })
    }))

  it('le rejeu ne reprend rien et ne redit rien', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 4, 'pot')
    const entree = randomUUID()
    await note([mange(skyr, 1, 'pot')], { entree })
    const rejeu = await note([mange(skyr, 1, 'pot')], { entree })
    expect(rejeu).toMatchObject({ status: 'ok', replay: true, pantry: null })
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 3 })
  }))

  it('pour l\'autre membre : le stock du foyer suit, la prise est à son nom', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 4, 'pot')
    expect((await note([mange(skyr, 1, 'pot')], { pour: lea })).pantry.outcome).toBe('followed')
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 3 })
    expect(await lesPrises()).toMatchObject([{ person_id: lea }])
  }))

  it('un refus ne prend rien', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 4, 'pot')
    expect(await note([mange(skyr, 1, 'pot'), { type: 'planned_dish', portion_id: randomUUID() }]))
      .toMatchObject({ status: 'aucun_plat_prevu' })
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 4, version: 1 })
    expect(await lesPrises()).toEqual([])
  }))
})

describe('annuler la saisie rend ce qui a été pris', () => {
  it('le produit remonte de ce qui a été pris ; la ligne partie à zéro revient avec son identifiant', () =>
    dans(async () => {
      const skyr = await unAliment('Skyr')
      const proche = await unProduit('Skyr', 1, 'pot', { date: '2026-11-22T00:00+01:00' })
      const pots = await unProduit('Skyr', 4, 'pot')
      const { entry } = await note([mange(skyr, 2, 'pot')])

      expect(await annule(entry)).toMatchObject({ status: 'ok' })

      expect(await leProduit(proche.id)).toEqual({ quantity: 1, unit: 'pot', version: 2 })
      expect(await leProduit(pots.id)).toEqual({ quantity: 4, unit: 'pot', version: 3 })
      expect(await lesPrises()).toEqual([])
    }))

  it('deux repas ont vidé le même produit : annuler le premier puis le second le rend entier', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 3, 'pot')
    const premier = (await note([mange(skyr, 1, 'pot')], { jour: HIER, repas: 'diner' })).entry
    const second = (await note([mange(skyr, 2, 'pot')])).entry
    expect(await leProduit(pots.id)).toBeUndefined()

    await annule(premier)
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 1 })
    await annule(second)
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 3 })
  }))

  it('un produit dit « Fini » depuis ne revient pas ; un produit passé de kg en g revient converti', () =>
    dans(async () => {
      const skyr = await unAliment('Skyr')
      const pates = await unAliment('Pâtes', 'assiette', 125)
      const pots = await unProduit('Skyr', 4, 'pot')
      const kilo = await unProduit('Pâtes', 1, 'kg', { lieu: 'placard' })
      const { entry } = await note([mange(skyr, 1, 'pot'), mange(pates, 250, 'g')])
      await comme('select public.fini_un_produit($1, $2) as r', [randomUUID(), pots.id])
      await comme('select public.change_un_produit($1, $2, $3) as r', [kilo.id, 2, '{"quantity": 750, "unit": "g"}'])

      expect(await annule(entry)).toMatchObject({ status: 'ok' })

      expect(await leProduit(pots.id)).toBeUndefined()
      expect(await leProduit(kilo.id)).toMatchObject({ quantity: 1000, unit: 'g' })
    }))

  it('un produit vidé de sa quantité depuis, ou passé dans une autre unité, ne bouge pas', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const riz = await unAliment('Riz', 'bol', 150)
    const pots = await unProduit('Skyr', 4, 'pot')
    const sac = await unProduit('Riz', 500, 'g', { lieu: 'placard' })
    const { entry } = await note([mange(skyr, 1, 'pot'), mange(riz, 100, 'g')])
    await comme('select public.change_un_produit($1, $2, $3) as r', [pots.id, 2, '{"quantity": null, "unit": null}'])
    await comme('select public.change_un_produit($1, $2, $3) as r', [sac.id, 2, '{"quantity": 2, "unit": "bol"}'])

    expect(await annule(entry)).toMatchObject({ status: 'ok' })

    expect(await leProduit(pots.id)).toMatchObject({ quantity: null, version: 3 })
    expect(await leProduit(sac.id)).toMatchObject({ quantity: 2, unit: 'bol', version: 3 })
  }))

  it('une annulation refusée ne rend rien', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 4, 'pot')
    const { entry } = await note([mange(skyr, 1, 'pot')])
    expect(await annule({ ...entry, version: entry.version + 1 })).toMatchObject({ status: 'saisie_perimee' })
    expect(await leProduit(pots.id)).toMatchObject({ quantity: 3 })
    expect(await lesPrises()).toHaveLength(1)
  }))
})

describe('meal_line_stock : la purge, l\'export et les droits', () => {
  it('la purge efface les prises de plus de 8 jours, au-delà de toute annulation', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 9, 'pot')
    await note([mange(skyr, 1, 'pot')], { jour: '2026-11-12', at: '2026-11-12T09:59:59+01:00' })
    await note([mange(skyr, 1, 'pot')], { jour: '2026-11-12', repas: 'diner', at: '2026-11-12T10:00:00+01:00' })
    const { rows: [{ n }] } = await c.query('select private.purge_des_prises_de_stock($1) as n', [MAINTENANT])
    expect(n).toBe(1)
    expect(await lesPrises()).toMatchObject([{ product_id: pots.id, taken: 1 }])
  }))

  it('la purge est planifiée chaque nuit', async () => {
    const { rows } = await c.query(`select schedule, command from cron.job where jobname = 'prises-de-stock-purge'`)
    expect(rows).toEqual([{ schedule: '41 3 * * *', command: 'select private.purge_des_prises_de_stock(now())' }])
  })

  it('l\'export de la personne porte ses prises, pas celles de l\'autre membre', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const pots = await unProduit('Skyr', 4, 'pot')
    await note([mange(skyr, 1, 'pot')])
    await note([mange(skyr, 2, 'pot')], { pour: lea, repas: 'diner' })

    const exporte = await comme('select public.export_my_data() as r', [])

    expect(exporte.meal_line_stocks).toEqual([{ extra_id: expect.any(String), product_id: pots.id, taken: 1,
      emptied: false, created_at: expect.any(String),
      product: expect.objectContaining({ label: 'Skyr', quantity: 4, unit: 'pot' }) }])
  }))

  it('la table est fermée au client', () => dans(async () => {
    await c.query(`select set_config('request.jwt.claims', $1, true)`,
      [JSON.stringify({ sub: sam.userId, role: 'authenticated' })])
    await c.query('set local role authenticated')
    await expect(c.query('select 1 from public.meal_line_stock')).rejects.toThrow(/permission denied/)
  }))
})

describe('le stock suit la saisie : les verrous', () => {
  let s: Actor
  let conjoint: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('stock-suit-verrous')
    conjoint = await sonConjoint(s, 'stock-suit-verrous-conjoint')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  async function deuxRepas(premier: unknown[], second: unknown[]) {
    const a = await connexion()
    const b = await connexion()
    ouvertes.push(a, b)
    try {
      await a.query('begin')
      expect(await note(premier, { qui: s.userId }, a)).toMatchObject({ status: 'ok' })
      await b.query('begin')
      const attente = suivie(note(second, { qui: conjoint }, b))
      await attends(300)
      expect(attente.fini).toBe(false)
      await a.query('commit')
      expect(await attente.p).toMatchObject({ status: 'ok' })
      await b.query('commit')
    } finally {
      await a.query('rollback').catch(() => {})
      await b.query('rollback').catch(() => {})
    }
  }

  async function nettoie() {
    await proprio.query('delete from public.meal_slot where household_id = $1', [s.householdId])
    await proprio.query('delete from public.meal_entry where household_id = $1', [s.householdId])
    await proprio.query('delete from public.stock_item where household_id = $1', [s.householdId])
    await proprio.query('delete from public.aliment where household_id = $1', [s.householdId])
  }

  it('deux membres mangent le même skyr : le second attend, puis prend à ce qui reste', async () => {
    try {
      const skyr = await unAliment('Skyr', 'pot', 150, s.householdId, proprio)
      const pots = await unProduit('Skyr', 4, 'pot', { foyer: s.householdId }, proprio)
      await deuxRepas([mange(skyr, 1, 'pot')], [mange(skyr, 1, 'pot')])
      expect(await leProduit(pots.id, proprio)).toMatchObject({ quantity: 2 })
    } finally {
      await nettoie()
    }
  })

  it('skyr puis riz, riz puis skyr : le second attend aussi, et chaque produit baisse des deux prises', async () => {
    try {
      const skyr = await unAliment('Skyr', 'pot', 150, s.householdId, proprio)
      const riz = await unAliment('Riz', 'bol', 150, s.householdId, proprio)
      const pots = await unProduit('Skyr', 4, 'pot', { foyer: s.householdId }, proprio)
      const sac = await unProduit('Riz', 500, 'g', { lieu: 'placard', foyer: s.householdId }, proprio)
      await deuxRepas([mange(skyr, 1, 'pot'), mange(riz, 100, 'g')], [mange(riz, 100, 'g'), mange(skyr, 1, 'pot')])
      expect(await leProduit(pots.id, proprio)).toMatchObject({ quantity: 2 })
      expect(await leProduit(sac.id, proprio)).toMatchObject({ quantity: 300 })
    } finally {
      await nettoie()
    }
  })
})
