/**
 * L'écriture du placement : `public.pose_un_placement` et `public.repond_au_placement` (plan Semaine et Frigo, W11c,
 * MS5b ; spec § 5.1 ; B1, D11, D12). Le placement pose chaque part sur sa case, ou ne pose rien : tout ce qui a changé
 * depuis la proposition (un repas passé, rempli, une part plus libre, plus bonne ou changée) refuse l'envoi entier, et la
 * fonction rend l'état propre, relu. L'identifiant du client est la trace du rejeu.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le dimanche 15 novembre 2026 à 17 h 30 (Paris) sauf mention. Les verrous, eux, se prouvent entre deux connexions, sur des
 * lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `placement-ecriture-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('placement-ecriture-sam')
  voisin = await makeActor('placement-ecriture-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Affectation = { day: string, meal?: string, person_id?: string, portion_id: string, portion_version?: number,
  slot_version?: number }
type Appel = { op?: string | null, curseur?: string | null, at?: string, qui?: string | null }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

/** Un appel comme `qui`, à l'heure `at`, puis retour au propriétaire, dans la transaction ouverte. */
async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {}) {
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await c.query('set local role authenticated')
  const { rows: [{ r }] } = await c.query(sql, valeurs)
  await c.query('reset role')
  return r as T
}

const enBase = (a: Affectation) => ({ meal: 'diner', person_id: sam.userId, portion_version: 1, slot_version: 0, ...a })

const pose = (affectations: Affectation[] | unknown, { op = randomUUID(), curseur = null, ...appel }: Appel = {}) =>
  comme('select public.pose_un_placement($1, $2, $3) as r',
    [op, JSON.stringify(Array.isArray(affectations) ? affectations.map(enBase) : affectations), curseur], appel)

const repond = (choix: string, { op = randomUUID(), curseur = null, ...appel }: Appel = {}) =>
  comme('select public.repond_au_placement($1, $2, $3) as r', [op, choix, curseur], appel)

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, created_at?: string,
  foyer?: string, taken_out_on?: string }
async function unePart({ label = 'Lasagnes aux légumes', location = 'frigo', state = 'au_frais', due_on,
  created_at = '2026-11-14T19:00:00Z', foyer = sam.householdId, taken_out_on }: Part, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       created_at, taken_out_on)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, '2026-11-14', $6, $7)
    returning id, version`, [foyer, label, location, state, due_on, created_at, taken_out_on ?? null])
  return p as { id: string, version: number }
}

async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', away = false,
  personne = sam.userId, foyer = sam.householdId }: { day: string, meal?: string, state?: string, away?: boolean,
  personne?: string, foyer?: string }, client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-15T12:00Z' end, $6, $7)
    returning id, version`, [foyer, personne, day, meal, state, portion, away])
  return s as { id: string, version: number }
}

const cases = async (foyer = sam.householdId, client: pg.Client = c) => (await client.query(
  `select user_profile_id as personne, to_char(day, 'YYYY-MM-DD') as day, meal, state, portion_id, set_by, away, version
     from public.meal_slot where household_id = $1 order by day, meal, user_profile_id`, [foyer])).rows

const operations = async () => (await c.query(
  `select id, person_id, kind, created_at from public.week_operation where household_id = $1 order by created_at, id`,
  [sam.householdId])).rows

const reponduLe = async () => (await c.query(
  'select answered_at from public.placement_state where household_id = $1', [sam.householdId])).rows[0]?.answered_at as
  Date | undefined

const repasDe = (semaine: R, day: string, personne = sam.userId, meal = 'dinner') =>
  semaine.days.find((d: R) => d.day === day).meals.find((m: R) => m.meal === meal).slots
    .find((s: R) => s.person_id === personne)

describe('poser un placement', () => {
  it('pose chaque part sur sa case, créée si elle manque, remplie si elle est vide, et rend la semaine', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-19' })
    const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-19' })
    const mangee = await unePart({ due_on: '2026-11-19', state: 'mangee' })
    const videe = await uneCase(mangee.id, { day: '2026-11-16', personne: lea })

    const r = await pose([
      { day: '2026-11-15', portion_id: lasagnes.id },
      { day: '2026-11-16', person_id: lea, portion_id: curry.id, slot_version: videe.version },
    ])

    expect(r).toMatchObject({ status: 'ok', outcome: 'done' })
    expect(r).not.toHaveProperty('facts')
    expect(await cases()).toEqual([
      { personne: sam.userId, day: '2026-11-15', meal: 'diner', state: 'prevu', portion_id: lasagnes.id,
        set_by: sam.userId, away: false, version: 1 },
      { personne: lea, day: '2026-11-16', meal: 'diner', state: 'prevu', portion_id: curry.id, set_by: sam.userId,
        away: false, version: videe.version + 1 },
    ])
    expect(repasDe(r.week, '2026-11-15')).toMatchObject({ state: 'planned', plan: { portion_id: lasagnes.id } })
    expect(repasDe(r.week, '2026-11-16', lea)).toMatchObject({ state: 'planned', plan: { portion_id: curry.id } })
    expect((await operations()).map(o => [o.person_id, o.kind, o.created_at.toISOString()]))
      .toEqual([[sam.userId, 'placement', '2026-11-15T16:30:00.000Z']])
  }))

  it("une part congelée se pose dès demain (elle sort la veille), jamais sur un repas de ce jour", () => dans(async () => {
    const congelee = await unePart({ location: 'congelateur', due_on: '2027-02-01' })
    expect(await pose([{ day: '2026-11-15', portion_id: congelee.id }])).toMatchObject({ status: 'semaine_changee' })
    expect(await pose([{ day: '2026-11-16', portion_id: congelee.id }])).toMatchObject({ status: 'ok' })
  }))

  it('un placement vide ne pose rien et répond aux parts neuves', () => dans(async () => {
    await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T10:00:00Z' })
    expect(await pose([], { curseur: '2026-11-15T10:00:00Z' })).toMatchObject({ status: 'ok', outcome: 'done' })
    expect(await cases()).toEqual([])
    expect(await reponduLe()).toEqual(new Date('2026-11-15T10:00:00Z'))
  }))

  it('est refusé sans personne ou sans foyer', () => dans(async () => {
    expect(await pose([], { qui: null })).toEqual({ status: 'aucun_foyer' })
    expect(await pose([], { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
  }))
})

describe('B1 : tout ce qui a changé depuis la proposition refuse tout', () => {
  /** Chaque cas prépare l'état et rend l'affectation qu'il refuse ; une affectation bonne l'accompagne toujours. */
  const refus: [string, () => Promise<Affectation>][] = [
    ['la case a été remplie depuis (Léa a prévu mardi soir)', async () => {
      const autre = await unePart({ due_on: '2026-11-19' })
      await uneCase(autre.id, { day: '2026-11-17' })
      return { day: '2026-11-17', portion_id: (await unePart({ due_on: '2026-11-19' })).id }
    }],
    ['le repas est prévu, même à la version envoyée', async () => {
      const autre = await unePart({ due_on: '2026-11-19' })
      const prevue = await uneCase(autre.id, { day: '2026-11-17' })
      return { day: '2026-11-17', slot_version: prevue.version, portion_id: (await unePart({ due_on: '2026-11-19' })).id }
    }],
    ['le repas est « pas là »', async () => {
      const absent = await uneCase(null, { day: '2026-11-17', away: true })
      return { day: '2026-11-17', slot_version: absent.version, portion_id: (await unePart({ due_on: '2026-11-19' })).id }
    }],
    ['le repas est noté', async () => {
      const saute = await uneCase(null, { day: '2026-11-17', state: 'saute' })
      return { day: '2026-11-17', slot_version: saute.version, portion_id: (await unePart({ due_on: '2026-11-19' })).id }
    }],
    ['le midi de ce jour est passé', async () => (
      { day: '2026-11-15', meal: 'dejeuner', portion_id: (await unePart({ due_on: '2026-11-19' })).id })],
    ["le repas est d'hier", async () => ({ day: '2026-11-14', portion_id: (await unePart({ due_on: '2026-11-19' })).id })],
    ["le repas est au-delà d'aujourd'hui + 6", async () => (
      { day: '2026-11-22', portion_id: (await unePart({ due_on: '2026-11-30' })).id })],
    ['le convive est d’un autre foyer', async () => (
      { day: '2026-11-17', person_id: voisin.userId, portion_id: (await unePart({ due_on: '2026-11-19' })).id })],
    ['la part a changé de version', async () => {
      const p = await unePart({ due_on: '2026-11-19' })
      return { day: '2026-11-17', portion_id: p.id, portion_version: p.version + 1 }
    }],
    ['la part est mangée', async () => (
      { day: '2026-11-17', portion_id: (await unePart({ due_on: '2026-11-19', state: 'mangee' })).id })],
    ['la part est à jeter', async () => ({ day: '2026-11-17', portion_id: (await unePart({ due_on: '2026-11-15' })).id })],
    ['le repas tombe le jour de sa date', async () => (
      { day: '2026-11-17', portion_id: (await unePart({ due_on: '2026-11-17' })).id })],
    ['la part est prise par une autre case', async () => {
      const prise = await unePart({ due_on: '2026-11-19' })
      await uneCase(prise.id, { day: '2026-11-16', personne: lea })
      const { rows: [{ version }] } = await c.query('select version from public.portion where id = $1', [prise.id])
      return { day: '2026-11-17', portion_id: prise.id, portion_version: version }
    }],
    ['la part attend son devenir', async () => {
      const enAttente = await unePart({ due_on: '2026-11-19' })
      await c.query(`insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
                     values ($1, $2, $3, '2026-11-14', 'diner', now())`, [enAttente.id, sam.householdId, lea])
      return { day: '2026-11-17', portion_id: enAttente.id }
    }],
    ["la part est d'un autre foyer", async () => (
      { day: '2026-11-17', portion_id: (await unePart({ due_on: '2026-11-19', foyer: voisin.householdId })).id })],
  ]

  it.each(refus)('%s : rien ne s’écrit, et l’état propre se relit', (_, prepare) => dans(async () => {
    const bonne = await unePart({ label: 'Gratin', due_on: '2026-11-19' })
    const refusee = await prepare()
    const avant = await cases()

    const r = await pose([{ day: '2026-11-16', portion_id: bonne.id }, refusee], { curseur: '2026-11-14T19:00:00Z' })

    expect(r.status).toBe('semaine_changee')
    expect(await cases()).toEqual(avant)
    expect(await operations()).toEqual([])
    expect(await reponduLe()).toBeUndefined()
    expect(r.facts).toMatchObject({ me: sam.userId, today: '2026-11-15' })
    expect(r.facts.portions.map((p: R) => p.portion_id)).toContain(bonne.id)
    expect(r.facts.meals).toContainEqual({ day: '2026-11-16', meal: 'dinner', person_id: sam.userId, slot_version: 0 })
    expect(repasDe(r.week, '2026-11-16')).toMatchObject({ state: 'nothing_planned' })
  }))

  it("(a) proposée lundi à 18 h : écrite à 23 h 59, posée ; à mardi 0 h 05, refusée (lundi soir est passé)", () =>
    dans(async () => {
      const p = await unePart({ due_on: '2026-11-19' })
      const lundiSoir = { day: '2026-11-16', portion_id: p.id }
      const lue = await comme('select public.placement_etat(null) as r', [], { at: '2026-11-16T18:00:00+01:00' })
      expect(lue.meals).toContainEqual({ day: '2026-11-16', meal: 'dinner', person_id: sam.userId, slot_version: 0 })

      expect(await pose([lundiSoir], { at: '2026-11-17T00:05:00+01:00' })).toMatchObject({ status: 'semaine_changee' })
      expect(await cases()).toEqual([])
      expect(await pose([lundiSoir], { at: '2026-11-16T23:59:00+01:00' })).toMatchObject({ status: 'ok' })
    }))

  it('(b) un curry sorti lundi (bon jusqu’à mercredi) posé mardi soir : écrit mercredi à 0 h 05, refusé', () =>
    dans(async () => {
      const curry = await unePart({ label: 'Curry', location: 'congelateur', state: 'decongelee', due_on: '2026-11-18',
                                    taken_out_on: '2026-11-16' })
      const mardiSoir = { day: '2026-11-17', portion_id: curry.id }
      expect(await pose([mardiSoir], { at: '2026-11-18T00:05:00+01:00' })).toMatchObject({ status: 'semaine_changee' })
      expect(await pose([mardiSoir], { at: '2026-11-17T20:00:00+01:00' })).toMatchObject({ status: 'ok' })
    }))

  it('(c) Léa mange la part entre la proposition et l’écriture : refusé', () => dans(async () => {
    const gratin = await unePart({ due_on: '2026-11-19' })
    const lue = await comme('select public.placement_etat(null) as r', [])
    const version = lue.portions.find((p: R) => p.portion_id === gratin.id).version
    await c.query(`update public.portion set state = 'mangee' where id = $1`, [gratin.id])

    expect(await pose([{ day: '2026-11-16', portion_id: gratin.id, portion_version: version }]))
      .toMatchObject({ status: 'semaine_changee' })
  }))

  it.each([
    ['dejeuner', '2026-11-16T14:59:00+01:00', 'ok'],
    ['dejeuner', '2026-11-16T15:00:00+01:00', 'semaine_changee'],
    ['diner', '2026-11-16T23:59:00+01:00', 'ok'],
    ['diner', '2026-11-17T00:00:00+01:00', 'semaine_changee'],
  ])('critère 29 : le %s du lundi, écrit à %s : %s', (meal, at, status) => dans(async () => {
    const p = await unePart({ due_on: '2026-11-19' })
    expect(await pose([{ day: '2026-11-16', meal, portion_id: p.id }], { at })).toMatchObject({ status })
  }))
})

describe('un envoi mal formé', () => {
  it.each([
    ['pas une liste', () => ({ day: '2026-11-16' })],
    ['un champ manque', () => [{ day: '2026-11-16', meal: 'diner', person_id: sam.userId, portion_id: randomUUID(),
                                 portion_version: 1 }]],
    ['un repas de l’API', () => [enBase({ day: '2026-11-16', meal: 'dinner', portion_id: randomUUID() })]],
    ['une collation', () => [enBase({ day: '2026-11-16', meal: 'collation', portion_id: randomUUID() })]],
    ['un jour illisible', () => [enBase({ day: 'demain', portion_id: randomUUID() })]],
    ['le même repas deux fois', () => [enBase({ day: '2026-11-16', portion_id: randomUUID() }),
                                       enBase({ day: '2026-11-16', portion_id: randomUUID() })]],
    ['la même part deux fois', () => {
      const p = randomUUID()
      return [enBase({ day: '2026-11-16', portion_id: p }), enBase({ day: '2026-11-17', portion_id: p })]
    }],
  ])('%s : donnees_invalides, rien ne s’écrit', (_, corps) => dans(async () => {
    expect(await comme('select public.pose_un_placement($1, $2, null) as r', [randomUUID(), JSON.stringify(corps())]))
      .toEqual({ status: 'donnees_invalides' })
    expect(await operations()).toEqual([])
  }))

  it('sans identifiant : donnees_invalides', () => dans(async () => {
    expect(await pose([], { op: null })).toEqual({ status: 'donnees_invalides' })
  }))
})

describe('le rejeu (D12)', () => {
  it('le même identifiant et le même contenu ne posent rien de plus : already_done', () => dans(async () => {
    const p = await unePart({ due_on: '2026-11-19' })
    const op = randomUUID()
    const envoi = [{ day: '2026-11-16', portion_id: p.id }]
    expect(await pose(envoi, { op, curseur: '2026-11-14T19:00:00Z' })).toMatchObject({ outcome: 'done' })
    const apres = await cases()

    const r = await pose(envoi, { op, curseur: '2026-11-14T19:00:00Z', at: '2026-11-15T18:00:00+01:00' })

    expect(r).toMatchObject({ status: 'ok', outcome: 'already_done' })
    expect(repasDe(r.week, '2026-11-16')).toMatchObject({ state: 'planned', plan: { portion_id: p.id } })
    expect(await cases()).toEqual(apres)
    expect(await operations()).toHaveLength(1)
  }))

  it.each([
    ['un autre contenu', { day: '2026-11-17' }, '2026-11-14T19:00:00Z', null],
    ['un autre curseur', {}, '2026-11-14T20:00:00Z', null],
    ['une autre personne', {}, '2026-11-14T19:00:00Z', 'lea'],
  ])('le même identifiant avec %s : identifiant_deja_utilise', (_, change, curseur, qui) => dans(async () => {
    const p = await unePart({ due_on: '2026-11-19' })
    const op = randomUUID()
    await pose([{ day: '2026-11-16', portion_id: p.id }], { op, curseur: '2026-11-14T19:00:00Z' })
    const apres = await cases()

    const r = await pose([{ day: '2026-11-16', portion_id: p.id, ...change }],
      { op, curseur, qui: qui === null ? sam.userId : lea })

    expect(r.status).toBe('identifiant_deja_utilise')
    expect(r).not.toHaveProperty('facts')
    expect(await cases()).toEqual(apres)
  }))

  it("l'identifiant d'un autre foyer, même contenu : identifiant_deja_utilise", () => dans(async () => {
    const op = randomUUID()
    expect(await pose([], { op, qui: voisin.userId })).toMatchObject({ status: 'ok' })
    expect(await pose([], { op })).toMatchObject({ status: 'identifiant_deja_utilise' })
  }))

  it("l'identifiant d'une réponse au placement : identifiant_deja_utilise", () => dans(async () => {
    const op = randomUUID()
    expect(await repond('manual', { op })).toMatchObject({ status: 'ok' })
    expect(await pose([], { op })).toMatchObject({ status: 'identifiant_deja_utilise' })
  }))

  it("un refus ne garde pas l'identifiant : renvoyé quand l'état le permet, il pose", () => dans(async () => {
    const p = await unePart({ due_on: '2026-11-19' })
    const op = randomUUID()
    const envoi = [{ day: '2026-11-16', portion_id: p.id }]
    expect(await pose(envoi, { op, at: '2026-11-17T00:05:00+01:00' })).toMatchObject({ status: 'semaine_changee' })
    expect(await pose(envoi, { op })).toMatchObject({ status: 'ok', outcome: 'done' })
  }))
})

describe('les parts neuves : le curseur rendu par la lecture', () => {
  it("répond jusqu'au curseur : une part créée après lui reste neuve", () => dans(async () => {
    await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T09:00:00Z' })
    await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T10:00:00Z' })

    await pose([], { curseur: '2026-11-15T09:00:00Z' })

    expect(await reponduLe()).toEqual(new Date('2026-11-15T09:00:00Z'))
    const semaine = await comme('select public.semaine_etat() as r', [])
    expect(semaine.fresh.count).toBe(1)
    expect(new Date((await comme('select public.placement_etat(null) as r', [])).cursor))
      .toEqual(new Date('2026-11-15T10:00:00Z'))
  }))

  it('un curseur lointain est borné par la plus récente part du foyer : il ne masque pas les parts à venir', () =>
    dans(async () => {
      await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T09:00:00Z' })
      await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T09:30:00Z', foyer: voisin.householdId })
      await pose([], { curseur: '2030-01-01T00:00:00Z' })
      expect(await reponduLe()).toEqual(new Date('2026-11-15T09:00:00Z'))
    }))

  it("une part datée après l'heure de la base ne la dépasse pas", () => dans(async () => {
    await unePart({ due_on: '2026-11-19', created_at: '2026-11-16T09:00:00Z' })
    await pose([], { curseur: '2026-11-16T09:00:00Z' })
    expect(await reponduLe()).toEqual(new Date(MAINTENANT))
  }))

  it('un curseur plus ancien que la dernière réponse ne la recule pas ; sans curseur, rien ne change', () =>
    dans(async () => {
      await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T09:00:00Z' })
      await pose([], { curseur: '2026-11-15T09:00:00Z' })
      await pose([], { curseur: '2026-11-15T08:00:00Z' })
      expect(await reponduLe()).toEqual(new Date('2026-11-15T09:00:00Z'))
      await pose([])
      expect(await reponduLe()).toEqual(new Date('2026-11-15T09:00:00Z'))
    }))

  it('sans curseur ni réponse passée, aucune ligne ne naît', () => dans(async () => {
    await pose([])
    expect(await reponduLe()).toBeUndefined()
  }))
})

describe('répondre à la bulle : « Je change », « Je le fais »', () => {
  it.each(['adjust', 'manual'])('%s : répond aux parts neuves, garde la trace, ne pose rien', (choix) => dans(async () => {
    await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T09:00:00Z' })

    const r = await repond(choix, { curseur: '2026-11-15T09:00:00Z' })

    expect(r).toMatchObject({ status: 'ok', outcome: 'done' })
    expect(r.week.fresh).toEqual({ count: 0, cursor: null })
    expect(await reponduLe()).toEqual(new Date('2026-11-15T09:00:00Z'))
    expect(await cases()).toEqual([])
    expect((await operations()).map(o => [o.person_id, o.kind])).toEqual([[sam.userId, 'placement_answer']])
    // « neuves » : la part laissée libre ne revient pas
    expect((await comme('select public.placement_etat(null) as r', [])).cursor).toBeNull()
  }))

  it('le rejeu : même réponse already_done ; autre réponse ou identifiant d’un placement, identifiant_deja_utilise', () =>
    dans(async () => {
      const op = randomUUID()
      expect(await repond('adjust', { op })).toMatchObject({ outcome: 'done' })
      expect(await repond('adjust', { op })).toMatchObject({ status: 'ok', outcome: 'already_done' })
      expect(await repond('manual', { op })).toEqual({ status: 'identifiant_deja_utilise' })
      const placement = randomUUID()
      await pose([], { op: placement })
      expect(await repond('adjust', { op: placement })).toEqual({ status: 'identifiant_deja_utilise' })
      expect(await operations()).toHaveLength(2)
    }))

  it.each([['un autre choix', 'later', randomUUID()], ['sans identifiant', 'adjust', null]])(
    '%s : donnees_invalides', (_, choix, op) => dans(async () => {
      expect(await repond(choix, { op })).toEqual({ status: 'donnees_invalides' })
      expect(await operations()).toEqual([])
    }))

  it('est refusée sans personne ou sans foyer', () => dans(async () => {
    expect(await repond('adjust', { qui: null })).toEqual({ status: 'aucun_foyer' })
    expect(await repond('adjust', { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
  }))
})

describe('les verrous : jamais 40P01', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('placement-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  /** Une transaction ouverte comme ce membre, à l'heure du fichier. */
  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }
  const poseDans = (o: pg.Client, affectations: Affectation[]) => o.query(
    'select public.pose_un_placement($1, $2, null) as r',
    [randomUUID(), JSON.stringify(affectations.map(a => ({ ...enBase(a), person_id: a.person_id ?? s.userId })))])
  const part = (due_on = '2026-11-19') => unePart({ due_on, foyer: s.householdId }, proprio)

  it('deux placements en ordres contraires : les repas se prennent triés, le second attend puis voit la semaine changée',
    async () => {
      const [a, b, x, y] = [await part(), await part(), await part(), await part()]
      // Le repas de mardi tenu, comme par un « Mangé » en cours : le premier placement prend lundi puis l'attend.
      const tenant = await ouvre(s.userId)
      await tenant.query(`select pg_advisory_xact_lock(hashtext('repas'), hashtext($1 || '2026-11-17diner'))`, [s.userId])
      const premier = await ouvre(s.userId)
      const p1 = suivie(poseDans(premier, [{ day: '2026-11-17', portion_id: a.id }, { day: '2026-11-16', portion_id: b.id }]))
      await attends(300)
      const second = await ouvre(l)
      const p2 = suivie(poseDans(second, [{ day: '2026-11-16', portion_id: x.id }, { day: '2026-11-17', portion_id: y.id }]))
      await attends(300)
      expect([p1.fini, p2.fini]).toEqual([false, false])

      await tenant.query('commit')
      expect((await p1.p).rows[0].r).toMatchObject({ status: 'ok' })
      await attends(300)
      expect(p2.fini, 'le second n’a pas attendu le premier').toBe(false)
      await premier.query('commit')
      expect((await p2.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
      await second.query('rollback')
      expect((await cases(s.householdId, proprio)).map(k => [k.day, k.portion_id]))
        .toEqual([['2026-11-16', b.id], ['2026-11-17', a.id]])
    })

  it('attend un « Mangé » du même repas (la clé de note_un_repas), puis pose', async () => {
    const p = await part()
    const mange = await ouvre(s.userId)
    await mange.query(`select public.note_un_repas($1, '2026-11-15', 'diner', '2026-11-15', 'diner', null, $2)`,
      [randomUUID(), JSON.stringify([{ type: 'planned_dish', portion_id: p.id }])])
    const placement = await ouvre(s.userId)
    const r = suivie(poseDans(placement, [{ day: '2026-11-15', portion_id: p.id }]))
    await attends(300)
    expect(r.fini, 'le placement n’a pas attendu le repas').toBe(false)
    await mange.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'ok' })
    await placement.query('rollback')
  })

  it("une case créée par l'ancienne appli pendant l'écriture : semaine_changee, jamais 23505", async () => {
    const p = await part()
    await proprio.query('begin')
    await uneCase(null, { day: '2026-11-18', personne: s.userId, foyer: s.householdId }, proprio)
    const placement = await ouvre(s.userId)
    const r = suivie(poseDans(placement, [{ day: '2026-11-18', portion_id: p.id }]))
    await attends(300)
    expect(r.fini, 'le placement n’a pas attendu la case').toBe(false)
    await proprio.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
    await placement.query('rollback')
  })
})
