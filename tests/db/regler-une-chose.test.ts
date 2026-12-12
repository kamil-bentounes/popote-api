/**
 * Régler une chose à faire et annuler un « Jeté » (parcours « Aujourd'hui », A9) : `public.regle_une_chose` et
 * `public.annule_un_jete`.
 *
 * Les deux fonctions sont appelées comme le client les appelle : rôle `authenticated`, `auth.uid()` posé, l'horloge de
 * la base (`popote.maintenant`) réglée au mercredi 10 mars 2027 à 19 h 30 (Paris = UTC+1). Chaque appel est validé,
 * sauf dans les cas de course, qui tiennent plusieurs transactions ouvertes. Chaque cas a son foyer (Sam et Léa). Ce
 * fichier ne remet jamais la base à zéro.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import pg from 'pg'
import { randomUUID } from 'node:crypto'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

const db = admin()
let proprietaire: pg.Client
let seconde: pg.Client
let troisieme: pg.Client

beforeAll(async () => {
  proprietaire = await connexion()
  seconde = await connexion()
  troisieme = await connexion()
})
afterAll(async () => {
  await proprietaire.end()
  await seconde.end()
  await troisieme.end()
})

const AUJOURDHUI = '2027-03-10'
const DEMAIN = '2027-03-11'
const SOIR = '2027-03-10T19:30:00+01:00'
const ECHUE = '2027-03-10T08:00:00+01:00'
const LASAGNES = 'Lasagnes aux légumes'
const CHILI = 'Chili con carne'

type Foyer = { sam: Actor; lea: Actor }

async function foyer(nom: string): Promise<Foyer> {
  const sam = await makeActor(`${nom}-sam`)
  const lea = await makeActor(`${nom}-lea`)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
  return { sam, lea }
}

type Part = { label?: string; location?: 'frigo' | 'congelateur'; state?: string; expiresAt?: string; id?: string }

async function part(membre: Actor, p: Part = {}) {
  const { data, error } = await db.from('portion').insert({
    ...(p.id ? { id: p.id } : {}),
    household_id: membre.householdId, label: p.label ?? LASAGNES, grams: 340, kcal: 480, protein_g: 31, fiber_g: 5,
    carb_g: 40, fat_g: 15, location: p.location ?? 'frigo', state: p.state ?? 'decongelee',
    expires_at: p.expiresAt ?? ECHUE,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

/** Une part décongelée, échue à 8 h ce matin : la chose « Jeter ». */
const aJeter = (membre: Actor, p: Part = {}) => part(membre, p)
/** Une part au congélateur : `take_out` la sort. */
const auCongelateur = (membre: Actor, p: Part = {}) =>
  part(membre, { location: 'congelateur', state: 'au_frais', expiresAt: '2027-06-01T12:00:00+02:00', ...p })

async function prevu(membre: Actor, portionId: string, day = DEMAIN, meal = 'diner') {
  const { data, error } = await db.from('meal_slot').insert({
    household_id: membre.householdId, user_profile_id: membre.userId, day, meal, state: 'prevu', portion_id: portionId,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

/** Ouvre une transaction comme le client et pose l'horloge de la base ; la transaction reste ouverte. */
async function commeLeClient(c: pg.Client, appelant: { userId: string }, now = SOIR) {
  await c.query('begin')
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: appelant.userId, role: 'authenticated' }), now])
  await c.query('set local role authenticated')
}

async function valide<T>(c: pg.Client, travail: () => Promise<T>): Promise<T> {
  try {
    const r = await travail()
    await c.query('commit')
    return r
  } catch (e) {
    await c.query('rollback')
    throw e
  }
}

type Chose = { kind: string; portion_ids: string[]; thawed_on?: string }
type Frigo = { state: string; portions: number; to_take_out: number; to_discard: number }
type Morceau = { chore: Chose | null; worlds: { fridge: Frigo } }
type Reglement = {
  status: string
  resolved?: number
  skipped?: number
  resolution_id?: string | null
  undo_until?: string | null
  outcome?: string
  today?: Morceau
}
type Annulation = { status: string; replay?: boolean; restored?: number; outcome?: string; today?: Morceau }

/** Règle dans une transaction ouverte comme le client ; la transaction reste ouverte. */
async function regleDans(c: pg.Client, appelant: { userId: string }, kind: string, ids: string[], now = SOIR) {
  await commeLeClient(c, appelant, now)
  const { rows } = await c.query(`select public.regle_une_chose($1, $2::uuid[], $3, 'diner') as r`,
    [kind, ids, AUJOURDHUI])
  return rows[0].r as Reglement
}

const regle = (appelant: { userId: string }, kind: string, ids: string[], now = SOIR) =>
  valide(proprietaire, () => regleDans(proprietaire, appelant, kind, ids, now))

async function annuleDans(c: pg.Client, appelant: { userId: string }, resolution: string, now = SOIR) {
  await commeLeClient(c, appelant, now)
  const { rows } = await c.query(`select public.annule_un_jete($1, $2, 'diner') as r`, [resolution, AUJOURDHUI])
  return rows[0].r as Annulation
}

const annule = (appelant: { userId: string }, resolution: string, now = SOIR) =>
  valide(proprietaire, () => annuleDans(proprietaire, appelant, resolution, now))

/** Un « Jeté » validé ; rend son identifiant. */
async function jete(appelant: { userId: string }, ids: string[]) {
  const r = await regle(appelant, 'discard_thawed', ids)
  expect(r).toMatchObject({ status: 'ok', resolved: ids.length })
  return r.resolution_id!
}

async function partDe(id: string) {
  const { rows } = await proprietaire.query(
    'select state, location, frozen_at, expires_at from public.portion where id = $1', [id])
  return rows[0]
}

async function caseDe(id: string) {
  const { rows } = await proprietaire.query('select state, portion_id from public.meal_slot where id = $1', [id])
  return rows[0]
}

async function reglementsDe(membre: Actor) {
  const { rows } = await proprietaire.query(
    'select id, cancelled_at, restored from public.chore_resolution where household_id = $1', [membre.householdId])
  return rows
}

const plus = (instant: string, secondes: number) => new Date(Date.parse(instant) + secondes * 1000).toISOString()

/** Un code d'erreur Postgres, ou `null` si la promesse aboutit. */
const codeDe = (p: Promise<unknown>) => p.then(() => null, (e: { code?: string }) => e.code ?? 'inconnu')

describe('Jeté', () => {
  it('la part passe à jetee, aucune case prévue ne la réclame plus, la tuile ne dit plus « à jeter »', async () => {
    const { sam, lea } = await foyer('jete')
    const lasagnes = await aJeter(sam)
    const chezSam = await prevu(sam, lasagnes)
    const chezLea = await prevu(lea, lasagnes, DEMAIN, 'dejeuner')
    await part(sam, { label: CHILI, state: 'au_frais', expiresAt: '2027-03-13T12:00:00+01:00' })

    const r = await regle(sam, 'discard_thawed', [lasagnes])

    expect(r).toMatchObject({ status: 'ok', resolved: 1, skipped: 0, outcome: 'done' })
    expect(r.today!.worlds.fridge).toMatchObject({ state: 'ok', to_discard: 0, portions: 1 })
    expect(r.today!.chore).toBeNull()
    expect((await partDe(lasagnes)).state).toBe('jetee')
    // La seule écriture sur la case d'un autre membre : la part n'existe plus.
    expect(await caseDe(chezSam)).toEqual({ state: 'prevu', portion_id: null })
    expect(await caseDe(chezLea)).toEqual({ state: 'prevu', portion_id: null })
    expect(await reglementsDe(sam)).toEqual([{ id: r.resolution_id, cancelled_at: null, restored: null }])
  })

  it('rend l’identifiant du « Jeté » et son échéance, l’heure de la base plus 30 s', async () => {
    const { sam } = await foyer('jete-echeance')
    const lasagnes = await aJeter(sam)

    const r = await regle(sam, 'discard_thawed', [lasagnes])

    expect(r.resolution_id).toMatch(/^[0-9a-f-]{36}$/)
    expect(Date.parse(r.undo_until!)).toBe(Date.parse(SOIR) + 30_000)
  })

  it('ne touche ni une part pas encore échue, ni une part au frais, ni une part mangée : skipped', async () => {
    const { sam } = await foyer('jete-non-eligibles')
    const echue = await aJeter(sam)
    const pasEchue = await aJeter(sam, { expiresAt: '2027-03-11T12:00:00+01:00' })
    const auFrais = await part(sam, { state: 'au_frais' })
    const mangee = await aJeter(sam)
    await proprietaire.query(`update public.portion set state = 'mangee' where id = $1`, [mangee])

    const r = await regle(sam, 'discard_thawed', [mangee, auFrais, pasEchue, echue])

    expect(r).toMatchObject({ status: 'ok', resolved: 1, skipped: 3, outcome: 'partly_done' })
    expect([(await partDe(pasEchue)).state, (await partDe(auFrais)).state, (await partDe(mangee)).state])
      .toEqual(['decongelee', 'au_frais', 'mangee'])
  })

  it('l’autre membre l’a déjà jetée : resolved 0, même forme, aucun « Jeté » à annuler', async () => {
    const { sam, lea } = await foyer('jete-deja')
    const lasagnes = await aJeter(sam)
    await jete(lea, [lasagnes])

    const r = await regle(sam, 'discard_thawed', [lasagnes])

    expect(r).toMatchObject({ status: 'ok', resolved: 0, skipped: 1, outcome: 'already_done',
      resolution_id: null, undo_until: null })
    expect(await reglementsDe(sam)).toHaveLength(1)
  })

  it('une part d’un autre foyer et une part inconnue : la même réponse, la part de l’autre intacte', async () => {
    const { sam } = await foyer('jete-oracle')
    const voisin = await makeActor('jete-oracle-voisin')
    const chezLeVoisin = await aJeter(voisin)

    const autre = await regle(sam, 'discard_thawed', [chezLeVoisin])
    const inconnue = await regle(sam, 'discard_thawed', [randomUUID()])

    expect(autre).toEqual(inconnue)
    expect(autre).toMatchObject({ status: 'ok', resolved: 0, skipped: 1 })
    expect((await partDe(chezLeVoisin)).state).toBe('decongelee')
  })

  it('la chose suivante : la part à jeter passe devant une part à sortir, même plus ancienne', async () => {
    const { sam } = await foyer('jete-suivante')
    const lasagnes = await aJeter(sam, { expiresAt: '2027-03-10T18:00:00+01:00' })
    const chili = await aJeter(sam, { label: CHILI, expiresAt: '2027-03-10T19:00:00+01:00' })
    // À sortir pour le déjeuner d'aujourd'hui, passé : l'échéance la plus ancienne des trois.
    const curry = await auCongelateur(sam, { label: 'Curry de pois chiches' })
    await prevu(sam, curry, AUJOURDHUI, 'dejeuner')

    const premiere = await regle(sam, 'discard_thawed', [lasagnes])
    const seconde = await regle(sam, 'discard_thawed', [chili])

    expect(premiere.today!.chore).toMatchObject({ kind: 'discard_thawed', portion_ids: [chili] })
    expect(seconde.today!.chore).toMatchObject({ kind: 'take_out', portion_ids: [curry] })
  })

  it('refuse un genre inconnu, une liste vide, plus de 50 parts, une part nulle ou en double, un moment faux', async () => {
    const { sam } = await foyer('jete-refus')
    const id = randomUUID()
    const appels: [string, unknown, string | null, string][] = [
      ['eat', [id], AUJOURDHUI, 'diner'],
      ['discard_thawed', [], AUJOURDHUI, 'diner'],
      ['discard_thawed', null, AUJOURDHUI, 'diner'],
      ['discard_thawed', Array.from({ length: 51 }, () => randomUUID()), AUJOURDHUI, 'diner'],
      ['discard_thawed', [id, null], AUJOURDHUI, 'diner'],
      ['discard_thawed', [id, id], AUJOURDHUI, 'diner'],
      ['take_out', [id], null, 'diner'],
      ['take_out', [id], AUJOURDHUI, 'collation'],
    ]
    for (const [kind, ids, day, meal] of appels) {
      await commeLeClient(proprietaire, sam)
      const code = await codeDe(proprietaire.query('select public.regle_une_chose($1, $2::uuid[], $3, $4)',
        [kind, ids, day, meal]))
      await proprietaire.query('rollback')
      expect(code, JSON.stringify([kind, ids?.toString().slice(0, 80), day, meal])).toBe('22023')
    }
  })

  it('50 parts passent', async () => {
    const { sam } = await foyer('jete-cinquante')
    const lasagnes = await aJeter(sam)
    const ids = [lasagnes, ...Array.from({ length: 49 }, () => randomUUID())]

    expect(await regle(sam, 'discard_thawed', ids)).toMatchObject({ status: 'ok', resolved: 1, skipped: 49 })
  })

  it('sans foyer : aucun_foyer', async () => {
    const orphelin = await makeOrphan()

    expect(await regle(orphelin, 'discard_thawed', [randomUUID()])).toEqual({ status: 'aucun_foyer' })
    expect(await annule(orphelin, randomUUID())).toEqual({ status: 'aucun_foyer' })
  })
})

describe('Je les sors', () => {
  it('deux parts de chili passent au frigo, décongelées, pour 24 h à l’horloge de la base ; pas de « Jeté »', async () => {
    const { sam } = await foyer('sortir')
    const [un, deux] = [await auCongelateur(sam, { label: CHILI }), await auCongelateur(sam, { label: CHILI })]

    const r = await regle(sam, 'take_out', [un, deux])

    expect(r).toMatchObject({ status: 'ok', resolved: 2, skipped: 0, outcome: 'done', resolution_id: null,
      undo_until: null })
    for (const id of [un, deux]) {
      const p = await partDe(id)
      expect(p).toMatchObject({ location: 'frigo', state: 'decongelee', frozen_at: null })
      const { rows: [{ attendu }] } = await proprietaire.query(
        `select extract(epoch from p.expires_at - e.at)::int as attendu from public.portion p
           join public.portion_event e on e.portion_id = p.id and e.kind = 'decongelee' where p.id = $1`, [id])
      expect(attendu).toBe(24 * 3600)
    }
    expect(await reglementsDe(sam)).toEqual([])
  })

  it('ne sort ni une part déjà au frigo ni une part mangée', async () => {
    const { sam } = await foyer('sortir-non-eligibles')
    const auFrigo = await part(sam, { state: 'au_frais', expiresAt: '2027-03-13T12:00:00+01:00' })
    const mangee = await auCongelateur(sam)
    await proprietaire.query(`update public.portion set state = 'mangee' where id = $1`, [mangee])

    expect(await regle(sam, 'take_out', [auFrigo, mangee]))
      .toMatchObject({ status: 'ok', resolved: 0, skipped: 2, outcome: 'already_done' })
    expect(await partDe(auFrigo)).toMatchObject({ location: 'frigo', state: 'au_frais' })
    expect(await partDe(mangee)).toMatchObject({ location: 'congelateur', state: 'mangee' })
  })
})

describe('annuler un « Jeté »', () => {
  it('la part redevient décongelée, son échéance inchangée : la chose revient en tête, la tuile redit « à jeter »',
    async () => {
      const { sam } = await foyer('annule-jete')
      const lasagnes = await aJeter(sam)
      const resolution = await jete(sam, [lasagnes])

      const r = await annule(sam, resolution, plus(SOIR, 10))

      expect(r).toMatchObject({ status: 'ok', replay: false, restored: 1, outcome: 'done' })
      expect(r.today!.chore).toMatchObject({ kind: 'discard_thawed', portion_ids: [lasagnes] })
      expect(r.today!.worlds.fridge).toMatchObject({ state: 'to_discard', to_discard: 1 })
      expect(await partDe(lasagnes)).toMatchObject({ state: 'decongelee', expires_at: new Date(ECHUE) })
    })

  it('l’annulation n’est pas une décongélation : le jour de décongélation de la chose reste celui d’avant', async () => {
    const { sam } = await foyer('annule-jete-journal')
    const lasagnes = await aJeter(sam)
    await proprietaire.query(
      `insert into public.portion_event (portion_id, household_id, kind, at)
       values ($1, $2, 'decongelee', now() - interval '3 days')`, [lasagnes, sam.householdId])
    const { rows: [{ jour }] } = await proprietaire.query(
      `select to_char((now() - interval '3 days') at time zone 'Europe/Paris', 'YYYY-MM-DD') as jour`)
    const resolution = await jete(sam, [lasagnes])

    const r = await annule(sam, resolution)

    expect(r.today!.chore).toMatchObject({ kind: 'discard_thawed', thawed_on: jour })
    const { rows } = await proprietaire.query(
      'select kind from public.portion_event where portion_id = $1 order by at desc, kind limit 1', [lasagnes])
    expect(rows).toEqual([{ kind: 'remise' }])
  })

  it('rejoué ou annulé de l’autre téléphone : la même réponse, sans effet', async () => {
    const { sam, lea } = await foyer('annule-jete-rejeu')
    const lasagnes = await aJeter(sam)
    const resolution = await jete(sam, [lasagnes])
    const premiere = await annule(sam, resolution)
    await jete(lea, [lasagnes])

    const seconde = await annule(lea, resolution)

    expect(seconde).toMatchObject({ status: 'ok', replay: true, restored: 1, outcome: 'already_done' })
    expect(premiere.restored).toBe(seconde.restored)
    expect((await partDe(lasagnes)).state).toBe('jetee')
  })

  it('à 30 s il s’annule encore ; à 31 s : annulation_trop_tard, avec l’état à jour, la part reste jetée', async () => {
    const { sam } = await foyer('annule-jete-tard')
    const [tard, juste] = [await aJeter(sam), await aJeter(sam, { label: CHILI })]
    const tropTard = await jete(sam, [tard])
    const aTemps = await jete(sam, [juste])

    const refus = await annule(sam, tropTard, plus(SOIR, 31))
    const accepte = await annule(sam, aTemps, plus(SOIR, 30))

    expect(refus.status).toBe('annulation_trop_tard')
    expect(refus.today!.worlds.fridge).toBeDefined()
    expect((await partDe(tard)).state).toBe('jetee')
    expect(accepte).toMatchObject({ status: 'ok', restored: 1 })
  })

  it('un « Jeté » d’un autre foyer et un inconnu : reglement_introuvable, le même corps', async () => {
    const { sam } = await foyer('annule-jete-oracle')
    const voisin = await makeActor('annule-jete-oracle-voisin')
    const chezLeVoisin = await aJeter(voisin)
    const sonJete = await jete(voisin, [chezLeVoisin])

    const autre = await annule(sam, sonJete)
    const inconnu = await annule(sam, randomUUID())

    expect(autre).toEqual({ status: 'reglement_introuvable' })
    expect(inconnu).toEqual(autre)
    expect((await partDe(chezLeVoisin)).state).toBe('jetee')
  })

  it('une part reprise entre-temps est ignorée : restored 0', async () => {
    const { sam, lea } = await foyer('annule-jete-reprise')
    const lasagnes = await aJeter(sam)
    const resolution = await jete(sam, [lasagnes])
    // Léa la reprend dans l'ancienne appli.
    await valide(proprietaire, async () => {
      await commeLui(proprietaire, lea.userId)
      await proprietaire.query(`update public.portion set state = 'au_frais' where id = $1`, [lasagnes])
    })

    expect(await annule(sam, resolution)).toMatchObject({ status: 'ok', restored: 0, outcome: 'already_done' })
    expect((await partDe(lasagnes)).state).toBe('au_frais')
  })

  it('une part reprise puis jetée de nouveau ailleurs n’est plus à ce « Jeté » : il ne la rend pas', async () => {
    const { sam, lea } = await foyer('annule-jete-rejetee')
    const lasagnes = await aJeter(sam)
    const resolution = await jete(sam, [lasagnes])
    await valide(proprietaire, async () => {
      await commeLui(proprietaire, lea.userId)
      await proprietaire.query(`update public.portion set state = 'decongelee' where id = $1`, [lasagnes])
      await proprietaire.query(`update public.portion set state = 'jetee' where id = $1`, [lasagnes])
    })

    expect(await annule(sam, resolution)).toMatchObject({ status: 'ok', restored: 0 })
    expect((await partDe(lasagnes)).state).toBe('jetee')
  })

  it('les cases libérées ne reprennent pas la part (limite écrite)', async () => {
    const { sam } = await foyer('annule-jete-cases')
    const lasagnes = await aJeter(sam)
    const chezSam = await prevu(sam, lasagnes)
    const resolution = await jete(sam, [lasagnes])

    await annule(sam, resolution)

    expect(await caseDe(chezSam)).toEqual({ state: 'prevu', portion_id: null })
  })
})

describe('le journal est fermé', () => {
  it('le client ne lit ni n’écrit les « Jeté »', async () => {
    const { sam } = await foyer('journal-ferme')
    const resolution = await jete(sam, [await aJeter(sam)])
    for (const sql of [
      'select * from public.chore_resolution',
      'select * from public.chore_resolution_portion',
      `update public.chore_resolution set cancelled_at = now() where id = '${resolution}'`,
    ]) {
      await commeLui(proprietaire, sam.userId)
      const code = await codeDe(proprietaire.query(sql))
      await proprietaire.query('rollback')
      expect(code, sql).toBe('42501')
    }
  })
})

describe('les courses', () => {
  it('les deux membres jettent en même temps, dans deux ordres : une transition, un « Jeté », sans interblocage',
    async () => {
      const { sam, lea } = await foyer('course-jete')
      const [a, b] = [await aJeter(sam), await aJeter(sam, { label: CHILI })]

      const premier = await regleDans(proprietaire, sam, 'discard_thawed', [a, b])
      const second = suivie(regleDans(seconde, lea, 'discard_thawed', [b, a]))
      try {
        await attends(300)
        expect(second.fini).toBe(false)
      } finally {
        await proprietaire.query('commit')
      }
      const r = await second.p
      await seconde.query('commit')

      expect(premier).toMatchObject({ resolved: 2, outcome: 'done' })
      expect(r).toMatchObject({ resolved: 0, skipped: 2, outcome: 'already_done', resolution_id: null })
      expect(await reglementsDe(sam)).toHaveLength(1)
    })

  it('Léa mange la part pendant que Sam la jette : Sam l’attend, relit, et ne jette pas une part mangée', async () => {
    const { sam, lea } = await foyer('course-mange')
    const lasagnes = await aJeter(sam)
    await prevu(lea, lasagnes, AUJOURDHUI, 'diner')

    await commeLeClient(seconde, lea)
    expect((await seconde.query(`select public.note_un_repas($1, $2, 'diner', $2, 'diner', null, $3) as r`,
      [randomUUID(), AUJOURDHUI, JSON.stringify([{ type: 'planned_dish', portion_id: lasagnes }])])).rows[0].r)
      .toMatchObject({ status: 'ok' })
    const jeter = suivie(regleDans(proprietaire, sam, 'discard_thawed', [lasagnes]))
    try {
      await attends(300)
      expect(jeter.fini).toBe(false)
    } finally {
      await seconde.query('commit')
    }
    const r = await jeter.p
    await proprietaire.query('commit')

    expect(r).toMatchObject({ resolved: 0, skipped: 1 })
    expect((await partDe(lasagnes)).state).toBe('mangee')
  })

  it('Sam jette pendant que Léa la mange : Léa attend, sans interblocage, et ne mange pas une part jetée', async () => {
    const { sam, lea } = await foyer('course-mange-apres')
    const lasagnes = await aJeter(sam)
    const chezLea = await prevu(lea, lasagnes, AUJOURDHUI, 'diner')

    await regleDans(proprietaire, sam, 'discard_thawed', [lasagnes])
    const manger = suivie(codeDe(valide(seconde, async () => {
      await commeLeClient(seconde, lea)
      return seconde.query(`select public.note_un_repas($1, $2, 'diner', $2, 'diner', null, $3) as r`,
        [randomUUID(), AUJOURDHUI, JSON.stringify([{ type: 'planned_dish', portion_id: lasagnes }])])
    })))
    try {
      await attends(300)
      expect(manger.fini).toBe(false)
    } finally {
      await proprietaire.query('commit')
    }

    expect(await manger.p).toBeNull()
    expect((await partDe(lasagnes)).state).toBe('jetee')
    expect((await caseDe(chezLea)).portion_id).toBeNull()
  })

  it('un choix de repas qui tient le plat et deux cases : le « Jeté » l’attend, sans interblocage', async () => {
    const { sam, lea } = await foyer('course-choix')
    const lasagnes = await aJeter(sam)
    await aJeter(sam)
    await prevu(sam, lasagnes, DEMAIN, 'dejeuner')

    await commeLeClient(seconde, sam)
    await seconde.query(`select public.choisir_un_repas($1, 'dejeuner', $2::uuid[], $3, $4)`, [DEMAIN,
      [sam.userId, lea.userId], AUJOURDHUI,
      JSON.stringify({ type: 'plat', recipe_id: null, label: LASAGNES, location: 'frigo', state: 'decongelee' })])
    const jeter = suivie(codeDe(valide(proprietaire, () => regleDans(proprietaire, lea, 'discard_thawed', [lasagnes]))))
    try {
      await attends(300)
      expect(jeter.fini).toBe(false)
    } finally {
      await seconde.query('commit')
    }

    expect(await jeter.p).toBeNull()
    expect((await partDe(lasagnes)).state).toBe('jetee')
  })

  it('les parts se prennent par identifiant, quel que soit l’ordre envoyé : pas d’interblocage avec un choix',
    async () => {
      const { sam, lea } = await foyer('course-ordre')
      // Deux parts du même plat, l'une avant l'autre dans l'ordre des identifiants, envoyées dans l'ordre inverse.
      const queue = randomUUID().slice(8)
      const petite = await aJeter(sam, { id: `00000000${queue}` })
      const grande = await aJeter(sam, { id: `ffffffff${queue}` })

      // Une troisième transaction tient la petite : le choix (par identifiant) l'attend en premier, sans rien tenir.
      await commeLui(troisieme, sam.userId)
      await troisieme.query('select 1 from public.portion where id = $1 for update', [petite])
      const choix = suivie(codeDe(valide(seconde, async () => {
        await commeLeClient(seconde, sam)
        return seconde.query(`select public.choisir_un_repas($1, 'dejeuner', $2::uuid[], $3, $4)`, [DEMAIN,
          [sam.userId, lea.userId], AUJOURDHUI,
          JSON.stringify({ type: 'plat', recipe_id: null, label: LASAGNES, location: 'frigo', state: 'decongelee' })])
      })))
      await attends(200)
      // Un « Jeté » qui prendrait la grande d'abord la tiendrait pendant que le choix, servi ensuite, la réclame.
      const jeter = suivie(codeDe(valide(proprietaire,
        () => regleDans(proprietaire, lea, 'discard_thawed', [grande, petite]))))
      try {
        await attends(300)
        expect([choix.fini, jeter.fini]).toEqual([false, false])
      } finally {
        await troisieme.query('commit')
      }

      expect([await choix.p, await jeter.p]).toEqual([null, null])
    })

  it('« Jeté » et son annulation en même temps : l’un attend l’autre, sans interblocage', async () => {
    const { sam, lea } = await foyer('course-annule')
    const [a, b] = [await aJeter(sam), await aJeter(sam, { label: CHILI })]
    const resolution = await jete(sam, [a, b])

    const annulation = await annuleDans(proprietaire, sam, resolution)
    const rejete = suivie(regleDans(seconde, lea, 'discard_thawed', [b, a]))
    try {
      await attends(300)
      expect(rejete.fini).toBe(false)
    } finally {
      await proprietaire.query('commit')
    }
    const r = await rejete.p
    await seconde.query('commit')

    expect(annulation).toMatchObject({ status: 'ok', restored: 2 })
    expect(r).toMatchObject({ status: 'ok', resolved: 2 })
    expect([(await partDe(a)).state, (await partDe(b)).state]).toEqual(['jetee', 'jetee'])
    // Le nouveau « Jeté » tient les parts : l'ancien, rejoué, ne les rend pas.
    expect(await annule(sam, resolution)).toMatchObject({ status: 'ok', replay: true })
    expect((await partDe(a)).state).toBe('jetee')
  })

  it('deux annulations du même « Jeté » en même temps : la seconde attend, puis rejoue', async () => {
    const { sam, lea } = await foyer('course-double-annule')
    const lasagnes = await aJeter(sam)
    const resolution = await jete(sam, [lasagnes])

    const premiere = await annuleDans(proprietaire, sam, resolution)
    const seconde_ = suivie(annuleDans(seconde, lea, resolution))
    try {
      await attends(300)
      expect(seconde_.fini).toBe(false)
    } finally {
      await proprietaire.query('commit')
    }
    const r = await seconde_.p
    await seconde.query('commit')

    expect(premiere).toMatchObject({ replay: false, restored: 1 })
    expect(r).toMatchObject({ replay: true, restored: 1 })
    expect(await reglementsDe(sam)).toMatchObject([{ restored: 1 }])
  })
})
