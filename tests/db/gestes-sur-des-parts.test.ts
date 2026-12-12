/**
 * Les gestes sur des parts choisies (plan Semaine et Frigo, W15 ; spec § 9 et § 10). « Jeter 2 parts » depuis la fiche
 * d'un plat : `public.jette_des_parts` jette les parts choisies, par identifiant et version, tout ou rien, et lâche les
 * repas prévus qui les portaient. « Annuler » : `public.annule_un_geste` rend à chaque part encore intacte son état et
 * ses dates d'avant pendant 30 s à l'heure de la base, sans la rattacher à ses repas.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le dimanche 15 novembre 2026 à 17 h 30 (Paris) sauf mention. Les verrous, eux, se prouvent entre deux connexions, sur
 * des lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'
const SIX_SECONDES_APRES = '2026-11-15T17:30:06+01:00'
const TRENTE_SECONDES_APRES = '2026-11-15T17:30:30+01:00'
const TRENTE_ET_UNE_SECONDES_APRES = '2026-11-15T17:30:31+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `gestes-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('gestes-sam')
  voisin = await makeActor('gestes-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string | null }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {},
  client: pg.Client = c) {
  await client.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await client.query('set local role authenticated')
  const { rows: [{ r }] } = await client.query(sql, valeurs)
  await client.query('reset role')
  return r as T
}

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, foyer?: string,
  dish?: string }
async function unePart({ label = 'Gratin dauphinois', location = 'frigo', state = 'au_frais', due_on,
  foyer = sam.householdId, dish }: Part, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       dish_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, '2026-11-14', $6)
    returning id, dish_id`, [foyer, label, location, state, due_on, dish ?? null])
  return p as { id: string, dish_id: string }
}

async function prevue(portion: string, day: string, meal = 'diner', personne = sam.userId, client: pg.Client = c,
  foyer = sam.householdId) {
  await client.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5)`, [foyer, personne, day, meal, portion])
}

/** Ce que le client envoie : chaque part avec sa version lue à l'instant. */
async function choisies(ids: string[], client: pg.Client = c) {
  const { rows } = await client.query(`select id, version from public.portion where id = any($1::uuid[])`, [ids])
  const versions = new Map(rows.map(r => [r.id, r.version]))
  return ids.map(id => ({ portion_id: id, version: versions.get(id) }))
}

const jette = async (dish: string, parts: unknown, { op = randomUUID(), ...appel }: Appel & { op?: string } = {}) =>
  comme('select public.jette_des_parts($1, $2, $3) as r', [op, dish, JSON.stringify(parts)], appel)
const annule = (geste: string, appel: Appel = {}) => comme('select public.annule_un_geste($1) as r', [geste], appel)

async function parts(ids: string[], client: pg.Client = c) {
  const { rows } = await client.query(`select id, location, state, frozen_at, taken_out_on, due_on::text, expires_at,
      discarded_at, version
    from public.portion where id = any($1::uuid[]) order by array_position($1::uuid[], id)`, [ids])
  return rows
}
async function cases(foyer = sam.householdId, client: pg.Client = c) {
  const { rows } = await client.query(`select user_profile_id, day::text, meal, state, portion_id from public.meal_slot
    where household_id = $1 order by day, meal, user_profile_id`, [foyer])
  return rows
}
async function gestes(client: pg.Client = c) {
  const { rows } = await client.query(`select g.id, g.kind, g.person_id, g.created_at, g.undone_at,
      coalesce(jsonb_agg(jsonb_build_object('portion_id', i.portion_id, 'before', i.before,
        'version_after', i.version_after) order by i.portion_id) filter (where i.portion_id is not null), '[]') as items
    from public.portion_gesture g left join public.portion_gesture_item i on i.gesture_id = g.id
    where g.household_id in ($1, $2) group by g.id order by g.created_at, g.id`, [sam.householdId, voisin.householdId])
  return rows
}
const instant = (t: string | null) => t && new Date(t).toISOString()
const idsDuPlat = (r: R) => (r.dish?.portions ?? []).map((p: R) => p.portion_id)

describe('jeter des parts choisies', () => {
  it('critère 32 : jette les parts choisies, lâche leurs repas prévus (ceux de Léa aussi) et rend le geste et le plat relu',
    () => dans(async () => {
      const a = await unePart({ due_on: '2026-11-19' })
      const b = await unePart({ due_on: '2026-11-19', dish: a.dish_id })
      const libre = await unePart({ due_on: '2026-11-19', dish: a.dish_id })
      await prevue(a.id, '2026-11-16')
      await prevue(b.id, '2026-11-17', 'dejeuner', lea)
      const envoi = await choisies([a.id, b.id])
      const op = randomUUID()

      const r = await jette(a.dish_id, envoi, { op })

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', gesture_id: op })
      expect(instant(r.undo_until)).toBe('2026-11-15T16:30:30.000Z')
      expect(r.released_meals).toEqual([
        { day: '2026-11-16', meal: 'dinner', person_id: sam.userId },
        { day: '2026-11-17', meal: 'lunch', person_id: lea },
      ])
      expect(r.dish.dish.dish_id).toBe(a.dish_id)
      expect(idsDuPlat(r)).toEqual([libre.id])
      const [ja, jb] = await parts([a.id, b.id])
      expect([ja.state, jb.state]).toEqual(['jetee', 'jetee'])
      expect(instant(ja.discarded_at)).toBe('2026-11-15T16:30:00.000Z')
      expect((await cases()).map(k => [k.day, k.state, k.portion_id])).toEqual([
        ['2026-11-16', 'prevu', null], ['2026-11-17', 'prevu', null]])
      const [g] = await gestes()
      expect(g).toMatchObject({ id: op, kind: 'discard', person_id: sam.userId, undone_at: null })
      expect(instant(g.created_at)).toBe('2026-11-15T16:30:00.000Z')
      const avant = { location: 'frigo', state: 'au_frais', frozen_at: null, taken_out_on: null, due_on: '2026-11-19' }
      expect(g.items).toEqual([a, b].sort((x, y) => x.id.localeCompare(y.id)).map(p => ({
        portion_id: p.id, before: expect.objectContaining(avant),
        version_after: (p.id === a.id ? ja : jb).version })))
    }))

  it('critère 43 : une part à jeter liée à un repas passé pas noté se jette, ce qui délie le repas (la réponse « Non »)',
    () => dans(async () => {
      const perimee = await unePart({ due_on: '2026-11-15' })
      await prevue(perimee.id, '2026-11-14')

      const r = await jette(perimee.dish_id, await choisies([perimee.id]))

      expect(r).toMatchObject({ status: 'ok', released_meals: [{ day: '2026-11-14', meal: 'dinner', person_id: sam.userId }],
        dish: null })
      expect((await parts([perimee.id]))[0].state).toBe('jetee')
      expect((await gestes())[0].items[0].before).toMatchObject({ state: 'au_frais', due_on: '2026-11-15' })
    }))

  it('un petit-déjeuner de l’ancienne appli lâche la part sans paraître dans released_meals (l’API ne connaît pas ce repas)',
    () => dans(async () => {
      const p = await unePart({ due_on: '2026-11-18' })
      await prevue(p.id, '2026-11-16', 'petit_dejeuner')

      expect(await jette(p.dish_id, await choisies([p.id]))).toMatchObject({ status: 'ok', released_meals: [] })
      const { rows } = await c.query(`select 1 from public.meal_slot where portion_id = $1`, [p.id])
      expect(rows).toEqual([])
    }))

  it('un repas mangé garde sa part remise au frigo depuis : jeter la part ne réécrit pas ce qui a été mangé',
    () => dans(async () => {
      const remise = await unePart({ due_on: '2026-11-18' })
      await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
        values ($1, $2, '2026-11-14', 'diner', 'mange', '2026-11-14T20:00+01:00', $3)`, [sam.householdId, sam.userId, remise.id])
      await c.query(`update public.portion set state = 'au_frais' where id = $1`, [remise.id])

      expect(await jette(remise.dish_id, await choisies([remise.id]))).toMatchObject({ status: 'ok', released_meals: [] })
      const { rows } = await c.query(`select state, portion_id from public.meal_slot where portion_id = $1`, [remise.id])
      expect(rows).toEqual([{ state: 'mange', portion_id: remise.id }])
    }))

  it('une part du congélateur ou sortie se jette aussi, et sa question « Et ta part ? » s’éteint', () => dans(async () => {
    const congelee = await unePart({ location: 'congelateur', due_on: '2027-01-30' })
    const sortie = await unePart({ state: 'decongelee', due_on: '2026-11-16', dish: congelee.dish_id })
    await c.query(`insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
      values ($1, $2, $3, '2026-11-14', 'diner', now())`, [sortie.id, sam.householdId, sam.userId])

    expect(await jette(congelee.dish_id, await choisies([congelee.id, sortie.id])))
      .toMatchObject({ status: 'ok', released_meals: [] })

    expect((await parts([congelee.id, sortie.id])).map(p => [p.location, p.state]))
      .toEqual([['congelateur', 'jetee'], ['frigo', 'jetee']])
    const { rows } = await c.query('select 1 from public.part_fate_pending where portion_id = $1', [sortie.id])
    expect(rows).toEqual([])
  }))

  it.each([
    ['mangée par Léa entre-temps', async (p: string) => {
      await c.query(`update public.portion set state = 'mangee' where id = $1`, [p]) }],
    ['prévue sur un repas entre-temps', async (p: string) => { await prevue(p, '2026-11-18') }],
    ['jetée entre-temps', async (p: string) => { await c.query(`update public.portion set state = 'jetee' where id = $1`, [p]) }],
    ['retirée entre-temps', async (p: string) => { await c.query('delete from public.portion where id = $1', [p]) }],
  ])('critère 27 : une part %s refuse tout, rien n’est jeté et le plat est relu', (_cas, change) => dans(async () => {
    const pressee = await unePart({ due_on: '2026-11-17' })
    const autre = await unePart({ due_on: '2026-11-19', dish: pressee.dish_id })
    const envoi = await choisies([pressee.id, autre.id])
    await change(pressee.id)

    const r = await jette(pressee.dish_id, envoi)

    expect(r.status).toBe('parts_changees')
    expect(r.dish.dish.dish_id).toBe(pressee.dish_id)
    expect(idsDuPlat(r)).toContain(autre.id)
    expect((await parts([autre.id]))[0].state).toBe('au_frais')
    expect(await gestes()).toEqual([])
  }))

  it.each([
    ['d’un autre plat', async () => (await unePart({ label: 'Curry', due_on: '2026-11-19' })).id],
    ['d’un autre foyer', async () => (await unePart({ due_on: '2026-11-19', foyer: voisin.householdId })).id],
    ['inconnue', async () => randomUUID()],
  ])('une part %s refuse tout : parts_changees', (_cas, intruse) => dans(async () => {
    const bonne = await unePart({ due_on: '2026-11-19' })
    const id = await intruse()

    const r = await jette(bonne.dish_id, [...await choisies([bonne.id]), { portion_id: id, version: 1 }])

    expect(r.status).toBe('parts_changees')
    expect((await parts([bonne.id, id])).map(p => p.state)).not.toContain('jetee')
    expect(await gestes()).toEqual([])
  }))

  it('critère 32 : « Jeté » deux fois ne jette qu’une fois ; rejoué, il rend le même geste sans rien refaire', () =>
    dans(async () => {
      const p = await unePart({ due_on: '2026-11-19' })
      const envoi = await choisies([p.id])
      const op = randomUUID()
      const premier = await jette(p.dish_id, envoi, { op })

      const rejoue = await jette(p.dish_id, envoi, { op, at: SIX_SECONDES_APRES })
      const encore = await jette(p.dish_id, envoi, { at: SIX_SECONDES_APRES })

      expect(rejoue).toEqual({ ...premier, outcome: 'already_done', released_meals: [] })
      expect(encore.status).toBe('parts_changees')
      expect((await gestes()).map(g => g.id)).toEqual([op])
    }))

  it('un identifiant déjà pris par un autre envoi ou par Léa : identifiant_deja_utilise, rien de plus', () =>
    dans(async () => {
      const [p, q] = [await unePart({ due_on: '2026-11-19' }), await unePart({ due_on: '2026-11-19' })]
      const op = randomUUID()
      await jette(p.dish_id, await choisies([p.id]), { op })

      expect(await jette(q.dish_id, await choisies([q.id]), { op })).toEqual({ status: 'identifiant_deja_utilise' })
      expect(await jette(p.dish_id, await choisies([p.id]), { op, qui: lea }))
        .toEqual({ status: 'identifiant_deja_utilise' })
      expect((await parts([q.id]))[0].state).toBe('au_frais')
    }))

  it.each([
    ['sans part', []],
    ['qui n’est pas une liste', { portion_id: 'P', version: 1 }],
    ['de 51 parts', Array.from({ length: 51 }, () => ({ portion_id: randomUUID(), version: 1 }))],
    ['deux fois la même part', [{ portion_id: 'P', version: 1 }, { portion_id: 'P', version: 1 }]],
    ['sans version', [{ portion_id: 'P' }]],
    ['une version négative', [{ portion_id: 'P', version: -1 }]],
    ['un identifiant illisible', [{ portion_id: 'gratin', version: 1 }]],
  ])('refuse un envoi %s : donnees_invalides, sans garder l’identifiant', (_cas, envoi) => dans(async () => {
    const p = await unePart({ due_on: '2026-11-19' })

    expect(await jette(p.dish_id, JSON.parse(JSON.stringify(envoi).replaceAll('"P"', `"${p.id}"`))))
      .toEqual({ status: 'donnees_invalides' })
    expect(await gestes()).toEqual([])
  }))

  it('rend introuvable un plat d’un autre foyer ou inconnu, sans garder l’identifiant', () => dans(async () => {
    const chez = await unePart({ due_on: '2026-11-19', foyer: voisin.householdId })

    expect(await jette(chez.dish_id, await choisies([chez.id]))).toEqual({ status: 'introuvable' })
    expect(await jette(randomUUID(), await choisies([chez.id]))).toEqual({ status: 'introuvable' })
    expect((await parts([chez.id]))[0].state).toBe('au_frais')
    expect(await gestes()).toEqual([])
  }))

  it('rend aucun_foyer sans foyer ou sans personne connectée', () => dans(async () => {
    const p = await unePart({ due_on: '2026-11-19' })
    expect(await jette(p.dish_id, await choisies([p.id]), { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await jette(p.dish_id, await choisies([p.id]), { qui: null })).toEqual({ status: 'aucun_foyer' })
  }))
})

describe('annuler un geste', () => {
  async function unJete() {
    const a = await unePart({ due_on: '2026-11-19' })
    const perimee = await unePart({ due_on: '2026-11-15', dish: a.dish_id })
    const libre = await unePart({ due_on: '2026-11-19', dish: a.dish_id })
    await prevue(a.id, '2026-11-16')
    const avant = await parts([a.id, perimee.id])
    const r = await jette(a.dish_id, await choisies([a.id, perimee.id]))
    expect(r.status).toBe('ok')
    return { a, perimee, libre, avant, geste: r.gesture_id as string }
  }
  const memesFaits = (p: R) => [p.location, p.state, p.frozen_at, p.taken_out_on, p.due_on, instant(p.expires_at)]

  it('critère 32 : dans les 6 s, chaque part retrouve son état et ses dates d’avant, « à jeter » comprise, sans son repas',
    () => dans(async () => {
      const { a, perimee, libre, avant, geste } = await unJete()

      const r = await annule(geste, { at: SIX_SECONDES_APRES })

      expect(r).toMatchObject({ status: 'ok', not_restored: [] })
      expect([...r.restored].sort()).toEqual([a.id, perimee.id].sort())
      expect(r.dish.dish.dish_id).toBe(a.dish_id)
      expect(idsDuPlat(r).sort()).toEqual([a.id, perimee.id, libre.id].sort())
      const apres = await parts([a.id, perimee.id])
      expect(apres.map(memesFaits)).toEqual(avant.map(memesFaits))
      expect(apres.map(p => p.discarded_at)).toEqual([null, null])
      expect(r.dish.portions.find((p: R) => p.portion_id === perimee.id).state).toBe('to_discard')
      expect((await cases()).map(k => k.portion_id)).toEqual([null])
      expect(instant((await gestes())[0].undone_at)).toBe('2026-11-15T16:30:06.000Z')
    }))

  it('accepte jusqu’à 30 s ; à 31 s, annulation_trop_tard, avec le plat relu, et rien ne bouge', () => dans(async () => {
    const { a, libre, geste } = await unJete()

    const tard = await annule(geste, { at: TRENTE_ET_UNE_SECONDES_APRES })
    expect(tard.status).toBe('annulation_trop_tard')
    expect(idsDuPlat(tard)).toEqual([libre.id])
    expect((await parts([a.id]))[0].state).toBe('jetee')

    expect(await annule(geste, { at: TRENTE_SECONDES_APRES })).toMatchObject({ status: 'ok' })
  }))

  it('critère 50 : rejouée, même après 30 s ou par Léa, l’annulation rend la même réponse et ne change plus rien', () =>
    dans(async () => {
      const { a, geste } = await unJete()
      const premiere = await annule(geste, { at: SIX_SECONDES_APRES })
      const versions = (await parts([a.id])).map(p => p.version)

      expect(await annule(geste, { at: TRENTE_ET_UNE_SECONDES_APRES })).toEqual(premiere)
      expect(await annule(geste, { qui: lea })).toEqual(premiere)
      expect((await parts([a.id])).map(p => p.version)).toEqual(versions)
    }))

  it('une part qui a bougé depuis le geste n’est pas rendue : not_restored', () => dans(async () => {
    const { a, perimee, geste } = await unJete()
    await c.query('update public.portion set grams = 350 where id = $1', [a.id])
    await c.query('delete from public.portion where id = $1', [perimee.id])

    const r = await annule(geste, { at: SIX_SECONDES_APRES })

    expect(r).toMatchObject({ status: 'ok', restored: [] })
    expect([...r.not_restored].sort()).toEqual([a.id, perimee.id].sort())
    expect((await parts([a.id]))[0].state).toBe('jetee')
  }))

  it('rend reglement_introuvable pour un geste d’un autre foyer ou inconnu, sans rien changer', () => dans(async () => {
    const { a, geste } = await unJete()

    expect(await annule(geste, { qui: voisin.userId, at: SIX_SECONDES_APRES })).toEqual({ status: 'reglement_introuvable' })
    expect(await annule(randomUUID(), { at: SIX_SECONDES_APRES })).toEqual({ status: 'reglement_introuvable' })
    expect((await parts([a.id]))[0].state).toBe('jetee')
    expect((await gestes())[0].undone_at).toBeNull()
  }))

  it('rend aucun_foyer sans foyer ou sans personne connectée', () => dans(async () => {
    expect(await annule(randomUUID(), { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await annule(randomUUID(), { qui: null })).toEqual({ status: 'aucun_foyer' })
  }))

  it('une congélation annulée remet la part au frigo, au frais, avec sa date et sans sortie (le drapeau du déclencheur)',
    () => dans(async () => {
      // Une date d'emballage, que le calcul du déclencheur ne redonnerait pas : l'annulation doit la rendre.
      const p = await unePart({ due_on: '2026-11-16' })
      const [avant] = await parts([p.id])
      const geste = randomUUID()
      await c.query(`update public.portion set location = 'congelateur', due_on = '2027-02-13' where id = $1`, [p.id])
      await c.query(`insert into public.portion_gesture (id, household_id, person_id, kind, contenu, created_at)
        values ($1, $2, $3, 'freeze', sha256('congeler'), $4)`, [geste, sam.householdId, sam.userId, MAINTENANT])
      await c.query(`insert into public.portion_gesture_item (gesture_id, portion_id, before, version_after)
        select $1, p.id, jsonb_build_object('location', $3::text, 'state', $4::text, 'frozen_at', null,
                 'taken_out_on', null, 'due_on', $5::date, 'expires_at', $6::timestamptz), p.version
          from public.portion p where p.id = $2`,
        [geste, p.id, avant.location, avant.state, avant.due_on, avant.expires_at])

      expect(await annule(geste, { at: SIX_SECONDES_APRES })).toMatchObject({ status: 'ok', restored: [p.id] })

      const [apres] = await parts([p.id])
      expect([apres.location, apres.state, apres.frozen_at, apres.taken_out_on, apres.due_on])
        .toEqual(['frigo', 'au_frais', null, null, '2026-11-16'])
      // Le drapeau ne survit pas à l'annulation : une sortie, dans la même transaction, est une décongélation.
      const autre = await unePart({ location: 'congelateur', due_on: '2027-01-30' })
      await c.query(`update public.portion set location = 'frigo' where id = $1`, [autre.id])
      expect((await parts([autre.id])).map(x => [x.state, x.taken_out_on === null])).toEqual([['decongelee', false]])
    }))
})

describe('le déclencheur des jours de la part, sous le drapeau popote.geste', () => {
  it('sans le drapeau, quitter le congélateur décongèle ; avec, la part revient au frais, sans jour de sortie', () =>
    dans(async () => {
      const sans = await unePart({ location: 'congelateur', due_on: '2027-01-30' })
      const avec = await unePart({ location: 'congelateur', due_on: '2027-01-30' })
      await c.query(`update public.portion set location = 'frigo' where id = $1`, [sans.id])
      await c.query(`select set_config('popote.geste', 'annule', true)`)
      await c.query(`update public.portion set location = 'frigo' where id = $1`, [avec.id])
      await c.query(`select set_config('popote.geste', '', true)`)

      expect((await parts([sans.id, avec.id])).map(p => [p.state, p.taken_out_on === null]))
        .toEqual([['decongelee', false], ['au_frais', true]])
    }))

  it('avec le drapeau, la date d’avant est rendue telle quelle, même égale à celle que le geste avait posée', () =>
    dans(async () => {
      // Sortie à 2 jours de sa date d'emballage : sortir a posé la même date, que le calcul ne redonnerait pas au retour.
      await c.query(`select set_config('popote.maintenant', $1, true)`, [MAINTENANT])
      const p = await unePart({ location: 'congelateur', due_on: '2026-11-17' })
      const sans = await unePart({ location: 'congelateur', due_on: '2026-11-17' })
      const remetsAuCongelateur = (id: string) => c.query(`update public.portion
        set location = 'congelateur', state = 'au_frais', frozen_at = timestamptz '2026-11-01T12:00Z',
            taken_out_on = null, due_on = '2026-11-17', expires_at = timestamptz '2026-11-17T08:00Z' where id = $1`, [id])
      await c.query(`update public.portion set location = 'frigo', due_on = '2026-11-17' where id = any($1::uuid[])`,
        [[p.id, sans.id]])
      await remetsAuCongelateur(sans.id)
      await c.query(`select set_config('popote.geste', 'annule', true)`)
      await remetsAuCongelateur(p.id)
      await c.query(`select set_config('popote.geste', '', true)`)

      expect((await parts([sans.id, p.id])).map(x => x.due_on)).toEqual(['2027-01-30', '2026-11-17'])
    }))
})

describe('les gestes, la purge, l’export et les droits', () => {
  it('la purge efface les gestes de plus de 24 h et leurs parts, et garde les autres, celui d’il y a 24 h juste compris',
    () => dans(async () => {
      const p = await unePart({ due_on: '2026-11-19' })
      const vieux = (await jette(p.dish_id, await choisies([p.id]), { at: '2026-11-14T17:29:59+01:00' })).gesture_id
      const q = await unePart({ due_on: '2026-11-19' })
      const juste = (await jette(q.dish_id, await choisies([q.id]), { at: '2026-11-14T17:30:00+01:00' })).gesture_id
      const r = await unePart({ due_on: '2026-11-19' })
      const recent = (await jette(r.dish_id, await choisies([r.id]))).gesture_id

      const { rows: [{ n }] } = await c.query('select private.purge_des_gestes($1) as n', [MAINTENANT])

      expect(n).toBe(1)
      expect((await gestes()).map(g => [g.id, g.items.length])).toEqual([[juste, 1], [recent, 1]])
      const { rows } = await c.query('select 1 from public.portion_gesture_item where gesture_id = $1', [vieux])
      expect(rows).toEqual([])
    }))

  it('la purge est planifiée toutes les heures', async () => {
    const { rows } = await c.query(`select schedule, command from cron.job where jobname = 'gestes-purge'`)
    expect(rows).toEqual([{ schedule: '17 * * * *', command: 'select private.purge_des_gestes(now())' }])
  })

  it('l’export de la personne porte ses gestes et ce qu’ils ont changé, sans l’empreinte, et pas ceux de Léa', () =>
    dans(async () => {
      const p = await unePart({ due_on: '2026-11-19' })
      const q = await unePart({ due_on: '2026-11-19' })
      const mien = (await jette(p.dish_id, await choisies([p.id]))).gesture_id
      await jette(q.dish_id, await choisies([q.id]), { qui: lea })

      const exporte = await comme('select public.export_my_data() as r', [])

      expect(exporte.portion_gestures).toEqual([{ id: mien, kind: 'discard', created_at: expect.any(String),
        undone_at: null, portions: [{ portion_id: p.id, before: expect.objectContaining({ state: 'au_frais' }),
          version_after: expect.any(Number), restored: null }] }])
    }))

  it('les tables sont fermées au client : il ne lit les gestes que par les fonctions', () => dans(async () => {
    await c.query(`select set_config('request.jwt.claims', $1, true)`,
      [JSON.stringify({ sub: sam.userId, role: 'authenticated' })])
    await c.query('set local role authenticated')
    for (const table of ['portion_gesture', 'portion_gesture_item']) {
      await c.query('savepoint lecture')
      await expect(c.query(`select 1 from public.${table}`)).rejects.toThrow(/permission denied/)
      await c.query('rollback to savepoint lecture')
    }
  }))

  it('les deux fonctions sont ouvertes au seul rôle authenticated, les cœurs à personne', async () => {
    const { rows } = await c.query(`select r.rolname,
        has_function_privilege(r.rolname, 'public.jette_des_parts(uuid, uuid, jsonb)', 'execute') as jeter,
        has_function_privilege(r.rolname, 'public.annule_un_geste(uuid)', 'execute') as annuler,
        has_function_privilege(r.rolname,
          'private.jette_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz)', 'execute') as coeur_jeter,
        has_function_privilege(r.rolname,
          'private.annule_un_geste_core(uuid, uuid, timestamptz)', 'execute') as coeur_annuler
      from pg_roles r where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
      order by r.rolname`)
    expect(rows).toEqual(['anon', 'authenticated', 'popote_api', 'popote_internal', 'service_role'].map(rolname => ({
      rolname, jeter: rolname === 'authenticated', annuler: rolname === 'authenticated', coeur_jeter: false,
      coeur_annuler: false })))
  })
})

describe('jeter, les verrous : un seul gagnant, jamais 40P01', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('gestes-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  /** Une transaction ouverte comme ce membre, à l'heure du fichier, sur une connexion à elle. */
  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }
  const jetteDans = (o: pg.Client, dish: string, envoi: unknown) => o.query(
    'select public.jette_des_parts($1, $2, $3) as r', [randomUUID(), dish, JSON.stringify(envoi)])
  const part = () => unePart({ due_on: '2026-11-19', foyer: s.householdId }, proprio)

  it('Sam et Léa jettent la même part ensemble : le second attend, puis parts_changees', async () => {
    const p = await part()
    const envoi = await choisies([p.id], proprio)
    const premier = await ouvre(s.userId)
    expect((await jetteDans(premier, p.dish_id, envoi)).rows[0].r).toMatchObject({ status: 'ok' })
    const second = await ouvre(l)
    const r = suivie(jetteDans(second, p.dish_id, envoi))
    await attends(300)
    expect(r.fini, 'le second n’a pas attendu le premier').toBe(false)
    await premier.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'parts_changees' })
    await second.query('rollback')
  })

  it('attend le repas qui porte la part (la clé de note_un_repas), puis voit la part mangée : parts_changees', async () => {
    const p = await part()
    await prevue(p.id, '2026-11-15', 'diner', s.userId, proprio, s.householdId)
    const envoi = await choisies([p.id], proprio)
    const mange = await ouvre(s.userId)
    await mange.query(`select pg_advisory_xact_lock(hashtext('repas'), hashtext($1 || '2026-11-15diner'))`, [s.userId])
    const jeter = await ouvre(l)
    const r = suivie(jetteDans(jeter, p.dish_id, envoi))
    await attends(300)
    expect(r.fini, 'jeter n’a pas attendu le repas').toBe(false)
    await mange.query(`reset role`)
    await mange.query(`update public.portion set state = 'mangee' where id = $1`, [p.id])
    await mange.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'parts_changees' })
    await jeter.query('rollback')
  })

  it('un placement qui pose la part pendant que Sam la jette : le placement attend, puis la semaine a changé', async () => {
    const p = await part()
    const envoi = await choisies([p.id], proprio)
    const jeter = await ouvre(s.userId)
    expect((await jetteDans(jeter, p.dish_id, envoi)).rows[0].r).toMatchObject({ status: 'ok' })
    const placement = await ouvre(l)
    const r = suivie(placement.query('select public.pose_un_placement($1, $2, null) as r', [randomUUID(), JSON.stringify([
      { day: '2026-11-18', meal: 'diner', person_id: l, portion_id: p.id, portion_version: envoi[0].version,
        slot_version: 0 }])]))
    await attends(300)
    expect(r.fini, 'le placement n’a pas attendu la part').toBe(false)
    await jeter.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
    await placement.query('rollback')
  })

  it('Sam et Léa annulent le même geste ensemble : la seconde attend, puis rend la même réponse', async () => {
    const p = await part()
    const jeter = await ouvre(s.userId)
    const { gesture_id: geste } = (await jetteDans(jeter, p.dish_id, await choisies([p.id], proprio))).rows[0].r
    await jeter.query('commit')
    const annuleDans = (o: pg.Client) => o.query('select public.annule_un_geste($1) as r', [geste])

    const premiere = await ouvre(s.userId)
    const attendue = (await annuleDans(premiere)).rows[0].r
    expect(attendue).toMatchObject({ status: 'ok', restored: [p.id], not_restored: [] })
    const seconde = await ouvre(l)
    const r = suivie(annuleDans(seconde))
    await attends(300)
    expect(r.fini, 'la seconde n’a pas attendu la première').toBe(false)
    await premiere.query('commit')
    expect((await r.p).rows[0].r).toEqual(attendue)
    await seconde.query('rollback')
  })
})
