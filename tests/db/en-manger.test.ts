/**
 * « En manger une » depuis la fiche d'un plat (plan Semaine et Frigo, W15c ; spec § 9, S8 ; D20, D21, A-1).
 * `public.mange_des_parts` est une enveloppe de `private.ecrit_un_repas` : des parts du plat, choisies avec leur
 * version, mangées au repas montré à l'écran (`day`, `meal`), jamais déduit de l'heure. Le repas est noté : si un autre
 * plat y était prévu, sa part prend le devenir donné (`part_fate`) ou attend sa réponse ; une part prévue ailleurs vide
 * ce repas (D21). La réponse porte l'« Aujourd'hui » de qui mange et la fiche relue ; un refus de parts, la fiche relue.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris) sauf mention. Les verrous se prouvent entre deux connexions, sur des
 * lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-20T10:00:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `en-manger-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('en-manger-sam')
  voisin = await makeActor('en-manger-voisin')
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {},
  client: pg.Client = c) {
  await client.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await client.query('set local role authenticated')
  const { rows: [{ r }] } = await client.query(sql, valeurs)
  await client.query('reset role')
  return r as T
}

type Part = { id: string, dish_id: string, version: number }
type FaitsDePart = { label?: string, location?: 'frigo' | 'congelateur', due_on?: string, cooked_on?: string,
  pour?: string | null, foyer?: string }
/** Une part de gratin du frigo, cuite jeudi, bonne jusqu'à dimanche : celles d'une même cuisson font un plat. */
async function unePart({ label = 'Gratin dauphinois', location = 'frigo', due_on = '2026-11-22',
  cooked_on = '2026-11-19', pour = null, foyer = sam.householdId }: FaitsDePart = {}, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on,
       cooked_on, for_user_id)
    values ($1, $2, 300, 420, 12, 3, 40, 22, $3, 'au_frais',
            case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end, $4, $5, $6)
    returning id, dish_id, version`, [foyer, label, location, due_on, cooked_on, pour])
  return p as Part
}

/** Une case prévue de `personne` ; la part qu'elle réserve monte de version : sa copie la suit. */
async function uneCase(personne: string, day: string, meal: string, part: Part | null = null,
  client: pg.Client = c, foyer = sam.householdId) {
  await client.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5)`, [foyer, personne, day, meal, part?.id ?? null])
  if (part) {
    const { rows: [p] } = await client.query('select version from public.portion where id = $1', [part.id])
    part.version = p.version
  }
}

type Envoi = Appel & { entry?: string, expired_ok?: boolean, part_fate?: string | null, today?: [string, string] }
const MANGE = `select public.mange_des_parts($1, $2, $3, $4, $5, $6, $7, $8, $9) as r`
const lesParts = (parts: Part[]) => JSON.stringify(parts.map(p => ({ portion_id: p.id, version: p.version })))

/** Sam mange des parts du plat au repas montré, à l'écran de vendredi midi. */
const mange = (dish: string, day: string, meal: string, parts: Part[] | unknown,
  { entry = randomUUID(), expired_ok = false, part_fate = null, today = ['2026-11-20', 'dejeuner'], ...appel }:
  Envoi = {}) =>
  comme(MANGE, [entry, dish, day, meal, Array.isArray(parts) ? lesParts(parts as Part[]) : JSON.stringify(parts),
    expired_ok, part_fate, ...today], appel)

const note = (day: string, meal: string, items: unknown, entry = randomUUID()) =>
  comme(`select public.note_un_repas_pour($1, $2, $3, $4, '2026-11-20', 'dejeuner', null, $5, null) as r`,
    [sam.userId, entry, day, meal, JSON.stringify(items)])

const annule = (entry: string) =>
  comme(`select public.annule_une_saisie($1, 1, '2026-11-20', 'dejeuner') as r`, [entry])

async function laPart(id: string) {
  const { rows } = await c.query('select location, state, version from public.portion where id = $1', [id])
  return rows[0] as R | undefined
}

async function laCase(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select state, portion_id from public.meal_slot
    where user_profile_id = $1 and day = $2 and meal = $3`, [personne, day, meal])
  return rows[0] as R | undefined
}

async function extrasDe(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select x.label, x.kcal::int, x.planifie
    from public.meal_extra x join public.meal_slot s on s.id = x.meal_slot_id
    where s.user_profile_id = $1 and s.day = $2 and s.meal = $3 order by x.label`, [personne, day, meal])
  return rows
}

async function saisie(entry: string) {
  const { rows } = await c.query(`select kind, person_id, noted_by, portion_id, prev_portion_id, cancelled_at
    from public.meal_entry where id = $1`, [entry])
  return rows[0] as R | undefined
}

async function enAttente(part: Part) {
  const { rows } = await c.query(`select person_id, day::text, meal from public.part_fate_pending
    where portion_id = $1`, [part.id])
  return rows
}

describe('en manger : le repas montré est noté', () => {
  it('« En manger une » sur le dîner où des lasagnes étaient prévues : le gratin est mangé, les lasagnes attendent '
    + 'leur réponse', () => dans(async () => {
    const lasagnes = await unePart({ label: 'Lasagnes', due_on: '2026-11-24' })
    await uneCase(sam.userId, '2026-11-20', 'diner', lasagnes)
    const gratin = await unePart()
    const entry = randomUUID()

    const r = await mange(gratin.dish_id, '2026-11-20', 'diner', [gratin], { entry })

    expect(r).toMatchObject({
      status: 'ok', replay: false, outcome: 'done', release_offer: null, lost_meals: [], replacement_offers: [],
      entry: { id: entry, version: 1, kind: 'meal', day: '2026-11-20', meal: 'dinner' },
      today: { meal_row: expect.any(Object) },
    })
    // Sa seule part mangée, le plat n'a plus de fiche.
    expect(r.dish).toBeNull()
    expect(await laCase(sam.userId, '2026-11-20', 'diner')).toEqual({ state: 'mange', portion_id: null })
    expect(await laPart(gratin.id)).toMatchObject({ state: 'mangee' })
    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais' })
    expect(await enAttente(lasagnes)).toEqual([{ person_id: sam.userId, day: '2026-11-20', meal: 'diner' }])
    expect(await extrasDe(sam.userId, '2026-11-20', 'diner'))
      .toEqual([{ label: 'Gratin dauphinois', kcal: 420, planifie: false }])
    expect(await saisie(entry)).toMatchObject({ kind: 'meal', person_id: sam.userId, noted_by: sam.userId,
      portion_id: null, prev_portion_id: lasagnes.id })
  }))

  it('la part prévue prend le devenir donné : à la poubelle, ou au frigo avec le prochain repas vide',
    () => dans(async () => {
      const [poubelle, frigo] = [await unePart({ label: 'Lasagnes', due_on: '2026-11-24' }),
        await unePart({ label: 'Lasagnes', due_on: '2026-11-24' })]
      await uneCase(sam.userId, '2026-11-19', 'diner', poubelle)
      await uneCase(sam.userId, '2026-11-20', 'diner', frigo)
      const [un, deux] = [await unePart(), await unePart()]

      expect(await mange(un.dish_id, '2026-11-19', 'diner', [un], { part_fate: 'trash' }))
        .toMatchObject({ status: 'ok', release_offer: null })
      const r = await mange(deux.dish_id, '2026-11-20', 'diner', [deux], { part_fate: 'fridge' })

      expect(await laPart(poubelle.id)).toMatchObject({ state: 'jetee' })
      expect(r.release_offer).toMatchObject({ portion_id: frigo.id, person_id: sam.userId })
      expect(await enAttente(frigo)).toEqual([])
    }))

  it('« Combien ? » 2 sur un déjeuner vide : deux parts au même repas ; la fiche relue garde la troisième',
    () => dans(async () => {
      const [un, deux, trois] = [await unePart(), await unePart(), await unePart()]

      const r = await mange(un.dish_id, '2026-11-20', 'dejeuner', [deux, un])

      expect(r).toMatchObject({ status: 'ok', entry: { kind: 'meal', meal: 'lunch' },
        dish: { dish: { dish_id: un.dish_id }, portions: [{ portion_id: trois.id }] } })
      expect(await laCase(sam.userId, '2026-11-20', 'dejeuner')).toEqual({ state: 'mange', portion_id: null })
      expect(await extrasDe(sam.userId, '2026-11-20', 'dejeuner')).toHaveLength(2)
    }))

  it('la part prévue à ce repas elle-même : mangée, sans question ; annulée, le repas la retrouve',
    () => dans(async () => {
      const gratin = await unePart()
      await uneCase(sam.userId, '2026-11-20', 'diner', gratin)
      const entry = randomUUID()

      expect(await mange(gratin.dish_id, '2026-11-20', 'diner', [gratin], { entry, part_fate: 'trash' }))
        .toMatchObject({ status: 'ok', entry: { kind: 'meal' }, release_offer: null, lost_meals: [] })
      expect(await laPart(gratin.id)).toMatchObject({ state: 'mangee' })
      expect(await enAttente(gratin)).toEqual([])

      expect(await annule(entry)).toMatchObject({ status: 'ok', restored_planned: true })
      expect(await laPart(gratin.id)).toMatchObject({ state: 'au_frais' })
      expect(await laCase(sam.userId, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: gratin.id })
      expect(await extrasDe(sam.userId, '2026-11-20', 'diner')).toEqual([])
    }))

  it('annulée, la saisie rend la part mangée et le plat prévu, qui n\'attend plus de réponse', () => dans(async () => {
    const lasagnes = await unePart({ label: 'Lasagnes', due_on: '2026-11-24' })
    await uneCase(sam.userId, '2026-11-20', 'diner', lasagnes)
    const gratin = await unePart()
    const entry = randomUUID()
    expect(await mange(gratin.dish_id, '2026-11-20', 'diner', [gratin], { entry })).toMatchObject({ status: 'ok' })

    expect(await annule(entry)).toMatchObject({ status: 'ok', restored_planned: true })

    expect(await laPart(gratin.id)).toMatchObject({ state: 'au_frais' })
    expect(await laCase(sam.userId, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: lasagnes.id })
    expect(await enAttente(lasagnes)).toEqual([])
    expect(await saisie(entry)).toMatchObject({ cancelled_at: expect.any(Date) })
  }))

  it('un repas déjà noté reçoit la part en plus ; une part du congélateur est sortie puis mangée',
    () => dans(async () => {
      const lasagnes = await unePart({ label: 'Lasagnes' })
      await uneCase(sam.userId, '2026-11-20', 'dejeuner', lasagnes)
      expect(await note('2026-11-20', 'dejeuner', [{ type: 'planned_dish', portion_id: lasagnes.id }]))
        .toMatchObject({ status: 'ok' })
      const curry = await unePart({ label: 'Curry', location: 'congelateur', due_on: '2027-01-30' })

      const r = await mange(curry.dish_id, '2026-11-20', 'dejeuner', [curry])

      expect(r).toMatchObject({ status: 'ok', entry: { kind: 'addition' } })
      expect(await laCase(sam.userId, '2026-11-20', 'dejeuner')).toEqual({ state: 'mange', portion_id: lasagnes.id })
      expect(await laPart(curry.id)).toMatchObject({ location: 'frigo', state: 'mangee' })
    }))

  it('D21 : la part prévue lundi soir pour Léa, mangée par Sam : Léa est avertie, un remplacement est offert, '
    + 'avec son plat à lui', () => dans(async () => {
      const deLea = await unePart({ due_on: '2026-11-24' })
      await uneCase(lea, '2026-11-23', 'diner', deLea)
      const libre = await unePart({ label: 'Lasagnes à la bolognaise', due_on: '2026-11-25' })

      const r = await mange(deLea.dish_id, '2026-11-20', 'dejeuner', [deLea])

      expect(r).toMatchObject({ status: 'ok', lost_meals: [{ day: '2026-11-23', meal: 'dinner', person_id: lea }],
        replacement_offers: [{ portion_id: libre.id, day: '2026-11-23', meal: 'dinner', person_id: lea,
          dish_id: libre.dish_id, short_name: 'Lasagnes à la bolognaise' }] })
      expect(await laCase(lea, '2026-11-23', 'diner')).toEqual({ state: 'prevu', portion_id: null })
      const { rows } = await c.query(`select owner_id, taken_by from public.portion_taken_notice
        where household_id = $1`, [sam.householdId])
      expect(rows).toEqual([{ owner_id: lea, taken_by: sam.userId }])
    }))

  it('Léa mange une part du plat : le repas noté est le sien', () => dans(async () => {
    const gratin = await unePart()
    const entry = randomUUID()

    expect(await mange(gratin.dish_id, '2026-11-20', 'dejeuner', [gratin], { entry, qui: lea }))
      .toMatchObject({ status: 'ok' })

    expect(await saisie(entry)).toMatchObject({ person_id: lea, noted_by: lea })
    expect(await laCase(lea, '2026-11-20', 'dejeuner')).toEqual({ state: 'mange', portion_id: null })
    expect(await laCase(sam.userId, '2026-11-20', 'dejeuner')).toBeUndefined()
  }))
})

describe('en manger : « Je l\'ai mangée » (A-1)', () => {
  it('une part à jeter se reconnaît mangée sur un repas passé seulement, avec `expired_ok`', () => dans(async () => {
    const aJeter = await unePart({ due_on: '2026-11-19' })

    expect(await mange(aJeter.dish_id, '2026-11-19', 'diner', [aJeter])).toMatchObject({
      status: 'part_non_eligible', parts: [{ portion_id: aJeter.id, reason: 'to_discard' }],
      dish: { dish: { dish_id: aJeter.dish_id } } })
    expect(await mange(aJeter.dish_id, '2026-11-20', 'dejeuner', [aJeter], { expired_ok: true }))
      .toMatchObject({ status: 'part_non_eligible', parts: [{ reason: 'to_discard' }] })
    expect(await laPart(aJeter.id)).toMatchObject({ state: 'au_frais', version: aJeter.version })

    expect(await mange(aJeter.dish_id, '2026-11-19', 'diner', [aJeter], { expired_ok: true }))
      .toMatchObject({ status: 'ok', entry: { kind: 'meal', day: '2026-11-19', meal: 'dinner' } })
    expect(await laPart(aJeter.id)).toMatchObject({ state: 'mangee' })
  }))
})

describe('en manger : les refus', () => {
  it('une version qui a changé, une part d\'un autre plat, inconnue ou d\'un autre foyer : parts_changees avec la '
    + 'fiche relue, rien n\'est écrit', () => dans(async () => {
    const gratin = await unePart()
    const lasagnes = await unePart({ label: 'Lasagnes' })
    const ailleurs = await unePart({ foyer: voisin.householdId })
    const entry = randomUUID()
    const refus = { status: 'parts_changees', dish: { dish: { dish_id: gratin.dish_id } } }

    const changee = await mange(gratin.dish_id, '2026-11-20', 'dejeuner', [{ ...gratin, version: gratin.version + 1 }],
      { entry })
    expect(changee).toMatchObject(refus)
    expect(Object.keys(changee).sort()).toEqual(['dish', 'status'])
    for (const intrus of [lasagnes, ailleurs, { ...gratin, id: randomUUID() }]) {
      expect(await mange(gratin.dish_id, '2026-11-20', 'dejeuner', [gratin, intrus], { entry }))
        .toMatchObject(refus)
    }
    expect(await saisie(entry)).toBeUndefined()
    expect(await laPart(gratin.id)).toMatchObject({ state: 'au_frais', version: gratin.version })
    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais', version: lasagnes.version })
  }))

  it('une part mangée ou jetée : part_non_eligible, avec la raison et la fiche relue', () => dans(async () => {
    const [bonne, mangee, jetee] = [await unePart(), await unePart(), await unePart()]
    await c.query(`update public.portion set state = 'mangee' where id = $1`, [mangee.id])
    await c.query(`update public.portion set state = 'jetee' where id = $1`, [jetee.id])
    for (const p of [mangee, jetee]) p.version = (await laPart(p.id))!.version

    const r = await mange(bonne.dish_id, '2026-11-20', 'dejeuner', [bonne, mangee, jetee])

    expect(r.status).toBe('part_non_eligible')
    expect(r.parts).toEqual(expect.arrayContaining([{ portion_id: mangee.id, reason: 'eaten' },
      { portion_id: jetee.id, reason: 'discarded' }]))
    expect(r.dish.portions.map((p: R) => p.portion_id)).toEqual([bonne.id])
    expect(r.today).toBeUndefined()
  }))

  it('la part prévue qui ne prend pas le devenir donné : part_non_eligible, avec sa raison', () => dans(async () => {
    const sortie = await unePart({ label: 'Curry', location: 'congelateur', due_on: '2027-01-30' })
    await c.query(`update public.portion set location = 'frigo' where id = $1`, [sortie.id])
    await uneCase(sam.userId, '2026-11-20', 'diner', sortie)
    const gratin = await unePart()

    expect(await mange(gratin.dish_id, '2026-11-20', 'diner', [gratin], { part_fate: 'freezer' })).toMatchObject({
      status: 'part_non_eligible', parts: [{ portion_id: sortie.id, reason: 'taken_out' }],
      dish: { dish: { dish_id: gratin.dish_id } } })
    expect(await laPart(gratin.id)).toMatchObject({ state: 'au_frais', version: gratin.version })
  }))

  it('le plat d\'un autre foyer ou inconnu : introuvable, sans fiche', () => dans(async () => {
    const ailleurs = await unePart({ foyer: voisin.householdId })

    expect(await mange(ailleurs.dish_id, '2026-11-20', 'dejeuner', [ailleurs])).toEqual({ status: 'introuvable' })
    expect(await mange(randomUUID(), '2026-11-20', 'dejeuner', [ailleurs])).toEqual({ status: 'introuvable' })
    expect(await laPart(ailleurs.id)).toMatchObject({ state: 'au_frais' })
  }))

  it('des parts mal formées, vides, en double ou trop nombreuses, un devenir inconnu : donnees_invalides',
    () => dans(async () => {
      const gratin = await unePart()
      const invalide = { status: 'donnees_invalides' }
      const une = { portion_id: gratin.id, version: gratin.version }

      for (const parts of [[], [une, une], [{ portion_id: gratin.id }], [{ ...une, version: 'deux' }],
        [{ ...une, portion_id: 'pas-un-uuid' }], { portion_id: gratin.id },
        Array.from({ length: 51 }, () => ({ portion_id: randomUUID(), version: 1 }))]) {
        expect(await mange(gratin.dish_id, '2026-11-20', 'dejeuner', parts)).toEqual(invalide)
      }
      expect(await mange(gratin.dish_id, '2026-11-20', 'dejeuner', [gratin], { part_fate: 'cave' })).toEqual(invalide)
      expect(await laPart(gratin.id)).toMatchObject({ state: 'au_frais', version: gratin.version })
    }))

  it('un repas à venir, trop ancien ou qui n\'est pas un repas de la semaine : cible_impossible', () => dans(async () => {
    const gratin = await unePart()

    for (const [day, meal] of [['2026-11-21', 'dejeuner'], ['2026-11-12', 'diner'], ['2026-11-20', 'collation']]) {
      expect(await mange(gratin.dish_id, day, meal, [gratin])).toEqual({ status: 'cible_impossible' })
    }
  }))

  it('un repas noté « rien » : repas_deja_note avec la fiche relue', () => dans(async () => {
    const gratin = await unePart()
    await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state)
      values ($1, $2, '2026-11-19', 'diner', 'saute')`, [sam.householdId, sam.userId])
    await c.query(`insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, finalisee,
      contenu) values ($1, $2, $3, $3, '2026-11-19', 'diner', 'nothing', true, sha256('rien'))`,
    [randomUUID(), sam.householdId, sam.userId])

    expect(await mange(gratin.dish_id, '2026-11-19', 'diner', [gratin]))
      .toMatchObject({ status: 'repas_deja_note', dish: { dish: { dish_id: gratin.dish_id } } })
  }))

  it('un moment d\'« Aujourd\'hui » illisible est une erreur de l\'appelant', () => dans(async () => {
    const gratin = await unePart()
    await expect(mange(gratin.dish_id, '2026-11-20', 'dejeuner', [gratin], { today: ['2026-11-20', 'collation'] }))
      .rejects.toThrow(/moment_invalide/)
  }))
})

describe('en manger : le rejeu', () => {
  it('le même envoi ne mange rien de plus ; le même identifiant pour une autre part, ou déjà pris par « Noter » : '
    + 'identifiant_deja_utilise', () => dans(async () => {
    const [un, deux] = [await unePart(), await unePart()]
    const entry = randomUUID()
    expect(await mange(un.dish_id, '2026-11-20', 'dejeuner', [un], { entry })).toMatchObject({ status: 'ok' })
    const version = (await laPart(un.id))!.version

    expect(await mange(un.dish_id, '2026-11-20', 'dejeuner', [un], { entry })).toMatchObject({
      status: 'ok', replay: true, outcome: 'already_done', entry: { id: entry, kind: 'meal' }, lost_meals: [],
      today: expect.any(Object), dish: { portions: [{ portion_id: deux.id }] } })
    expect(await laPart(un.id)).toMatchObject({ version })
    expect(await mange(un.dish_id, '2026-11-20', 'dejeuner', [deux], { entry }))
      .toMatchObject({ status: 'identifiant_deja_utilise' })

    const noteParLaFiche = randomUUID()
    const choisie = { type: 'chosen_portion', portion_id: deux.id, portion_version: deux.version, expired_ok: false }
    expect(await note('2026-11-19', 'diner', [choisie], noteParLaFiche)).toMatchObject({ status: 'ok' })
    expect(await mange(deux.dish_id, '2026-11-19', 'diner', [deux], { entry: noteParLaFiche }))
      .toMatchObject({ status: 'identifiant_deja_utilise' })
  }))
})

describe('en manger : les droits', () => {
  it('le seul rôle authenticated', async () => {
    const { rows } = await c.query(`select r.rolname from pg_roles r
      where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
        and has_function_privilege(r.rolname,
          'public.mange_des_parts(uuid, uuid, date, text, jsonb, boolean, text, date, text)', 'execute')`)
    expect(rows).toEqual([{ rolname: 'authenticated' }])
  })
})

describe('en manger : les verrous', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('en-manger-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }

  const parLaFiche = (o: pg.Client, day: string, part: Part) => o.query(`select public.mange_des_parts($1, $2, $3,
    'diner', $4, false, 'fridge', '2026-11-20', 'dejeuner') as r`, [randomUUID(), part.dish_id, day, lesParts([part])])
  const parNoter = (o: pg.Client, day: string, prevue: Part) => o.query(`select public.note_un_repas_pour($1, $2, $3,
    'diner', '2026-11-20', 'dejeuner', null, $4, null) as r`,
  [s.userId, randomUUID(), day, JSON.stringify([{ type: 'planned_dish', portion_id: prevue.id }])])

  it('Sam par la fiche, Léa par « Mangé » sur le même dîner de Sam, dans les deux ordres : l\'un attend l\'autre, '
    + 'sans interblocage', async () => {
    for (const [day, ficheDAbord] of [['2026-11-20', true], ['2026-11-19', false]] as const) {
      const prevue = await unePart({ label: 'Lasagnes', foyer: s.householdId }, proprio)
      const gratin = await unePart({ foyer: s.householdId }, proprio)
      await uneCase(s.userId, day, 'diner', prevue, proprio, s.householdId)

      const [deSam, deLea] = [await ouvre(s.userId), await ouvre(l)]
      const fiche = () => parLaFiche(deSam, day, gratin)
      const noter = () => parNoter(deLea, day, prevue)
      const [premier, second] = ficheDAbord ? [deSam, deLea] : [deLea, deSam]
      expect((await (ficheDAbord ? fiche() : noter())).rows[0].r).toMatchObject({ status: 'ok' })
      const r = suivie(ficheDAbord ? noter() : fiche())
      await attends(300)
      expect(r.fini).toBe(false)

      await premier.query('commit')

      const fin = (await r.p).rows[0].r
      await second.query('commit')
      // Noté par la fiche, le dîner n'a plus rien à noter par « Mangé » ; noté d'abord, il reçoit la part en plus.
      expect(fin).toMatchObject(ficheDAbord
        ? { status: 'ok', outcome: 'already_done', entry: null }
        : { status: 'ok', entry: { kind: 'addition' } })
      const { rows } = await proprio.query('select state from public.portion where id = $1', [gratin.id])
      expect(rows).toEqual([{ state: 'mangee' }])
    }
  })
})
