/**
 * La case et ses versions (plan Semaine et Frigo, W6, MS3 ; D6, D7, D12, D20 à D22).
 *
 * `meal_slot.version` ne bouge que si la case change ; un extra posé, changé, retiré ou déplacé la fait
 * monter (`extras_seq`) ; poser ou lâcher une part fait monter la version de la part (`reservation_seq`).
 * « Pas là » et « Je ne sais plus » retombent d'eux-mêmes quand la case cesse d'être prévue et vide.
 * L'ancienne appli, qui écrit en `authenticated`, ne voit rien de tout cela et n'est jamais refusée.
 *
 * Chaque cas tourne dans une transaction annulée.
 */
import { readFileSync } from 'node:fs'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('case-sam')
  voisin = await makeActor('case-voisin')
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `case-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
})
afterAll(async () => { await c.end() })

async function annule(f: () => Promise<void>) {
  await c.query('begin')
  try { await f() } finally { await c.query('rollback') }
}

/** Dans la transaction ouverte, la suite s'exécute comme ce membre, en `authenticated` (l'ancienne appli). */
async function enMembre(userId: string) {
  await c.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: userId, role: 'authenticated' })])
  await c.query('set local role authenticated')
}

const CASE = 'id, version, extras_seq, away, catchup_skipped, state, portion_id'

async function insere(table: string, ligne: Record<string, unknown>, retour = 'id') {
  const noms = Object.keys(ligne)
  const { rows: [r] } = await c.query(
    `insert into public.${table} (${noms.join(', ')}) values (${noms.map((_, i) => `$${i + 1}`).join(', ')})
     returning ${retour}`, Object.values(ligne))
  return r
}

async function modifie(table: string, id: string, champs: Record<string, unknown>, retour = 'id') {
  const noms = Object.keys(champs)
  const { rows: [r] } = await c.query(
    `update public.${table} set ${noms.map((n, i) => `${n} = $${i + 2}`).join(', ')} where id = $1
     returning ${retour}`, [id, ...Object.values(champs)])
  return r
}

const uneCase = (champs: Record<string, unknown> = {}) => insere('meal_slot', {
  household_id: sam.householdId, user_profile_id: sam.userId, day: '2026-11-16', meal: 'diner', ...champs }, CASE)
const changeLaCase = (id: string, champs: Record<string, unknown>) => modifie('meal_slot', id, champs, CASE)
const unePart = async (label = 'Lasagnes', foyer = sam.householdId) => (await insere('portion', {
  household_id: foyer, label, grams: 400, kcal: 480, protein_g: 31, fiber_g: 4, carb_g: 40, fat_g: 20 })).id as string
const laPart = async (id: string) =>
  (await c.query('select reservation_seq, version, state from public.portion where id = $1', [id])).rows[0]
const laCase = async (id: string) =>
  (await c.query(`select ${CASE} from public.meal_slot where id = $1`, [id])).rows[0]

describe('la version de la case', () => {
  it('naît à 1, monte d’un quand la case change, pas sans, et aucun client ne la fixe', () => annule(async () => {
    const s = await uneCase({ version: 50 })
    expect(s.version).toBe(1)
    expect((await changeLaCase(s.id, { state: 'prevu' })).version).toBe(1)
    expect((await changeLaCase(s.id, { catchup_skipped: true })).version).toBe(2)
    expect((await changeLaCase(s.id, { version: 99 })).version).toBe(2)
  }))

  it('l’ancienne appli écrit cases et extras en `authenticated` ; chaque extra change la version de sa case, sans verrou',
    () => annule(async () => {
      await enMembre(sam.userId)
      const a = await uneCase()
      const b = await uneCase({ meal: 'dejeuner' })
      const extra = (await insere('meal_extra', { meal_slot_id: a.id, label: 'Resto', kcal: 0 })).id
      expect(await laCase(a.id)).toMatchObject({ version: 2, extras_seq: 1 })
      await modifie('meal_extra', extra, { label: 'Resto italien' })
      expect((await laCase(a.id)).version).toBe(3)
      await modifie('meal_extra', extra, { meal_slot_id: b.id })
      expect([(await laCase(a.id)).version, (await laCase(b.id)).version], 'déplacé : les deux cases changent')
        .toEqual([4, 2])
      await c.query('delete from public.meal_extra where id = $1', [extra])
      expect((await laCase(b.id)).version).toBe(3)
      expect((await changeLaCase(a.id, { state: 'saute' })).version).toBe(5)
      expect((await c.query('delete from public.meal_slot where id = $1', [a.id])).rowCount).toBe(1)
      const { rows: verrous } = await c.query(`select locktype, mode from pg_locks
        where pid = pg_backend_pid() and (locktype = 'advisory' or mode not in
          ('AccessShareLock', 'RowShareLock', 'RowExclusiveLock', 'ExclusiveLock'))`)
      expect(verrous, 'les déclencheurs ne prennent aucun verrou à eux').toEqual([])
    }))
})

describe('« pas là » et « je ne sais plus »', () => {
  it('« pas là » retombe dès qu’une part est posée, que la case est mangée ou sautée', () => annule(async () => {
    const p = await unePart()
    const soir = await uneCase({ away: true })
    expect(soir.away).toBe(true)
    expect((await changeLaCase(soir.id, { portion_id: p })).away).toBe(false)
    const midi = await uneCase({ meal: 'dejeuner', away: true })
    expect((await changeLaCase(midi.id, { state: 'mange', eaten_at: '2026-11-16T13:00:00+01:00' })).away).toBe(false)
    expect((await uneCase({ day: '2026-11-17', portion_id: p, away: true })).away).toBe(false)
    expect((await uneCase({ day: '2026-11-18', state: 'saute', away: true })).away).toBe(false)
  }))

  it('« je ne sais plus » retombe quand la case n’est plus prévue', () => annule(async () => {
    const s = await uneCase({ catchup_skipped: true })
    expect(s.catchup_skipped).toBe(true)
    expect((await changeLaCase(s.id, { state: 'saute' })).catchup_skipped).toBe(false)
    expect((await uneCase({ day: '2026-11-17', state: 'saute', catchup_skipped: true })).catchup_skipped).toBe(false)
  }))

  it('l’ancienne appli choisit un repas sur une case « pas là » : la case prend la part', () => annule(async () => {
    const aujourdhui = new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/Paris' })
    const label = `Gratin ${Date.now()}`
    const p = await unePart(label)
    const s = await uneCase({ day: aujourdhui, away: true })
    await enMembre(sam.userId)
    await c.query('select public.choisir_un_repas($1, $2, $3, $4, $5)', [aujourdhui, 'diner', [sam.userId], aujourdhui,
      { type: 'plat', recipe_id: null, label, location: 'frigo', state: 'au_frais' }])
    expect(await laCase(s.id)).toMatchObject({ portion_id: p, away: false })
  }))
})

describe('la case qui prend ou lâche une part change la version de la part', () => {
  it('poser, déplacer, manger, retirer : l’ancienne et la nouvelle part montent, rien d’autre ne les bouge',
    () => annule(async () => {
      const [p1, p2] = [await unePart(), await unePart()]
      const s = await uneCase({ portion_id: p1 })
      expect(await laPart(p1)).toMatchObject({ reservation_seq: 1, version: 2 })
      await changeLaCase(s.id, { catchup_skipped: true })
      expect((await laPart(p1)).reservation_seq).toBe(1)
      await changeLaCase(s.id, { portion_id: p2 })
      expect([(await laPart(p1)).reservation_seq, (await laPart(p2)).reservation_seq]).toEqual([2, 1])
      await changeLaCase(s.id, { state: 'mange', eaten_at: '2026-11-16T20:00:00+01:00' })
      expect(await laPart(p2)).toMatchObject({ reservation_seq: 2, state: 'mangee' })
      await c.query('delete from public.meal_slot where id = $1', [s.id])
      expect((await laPart(p2)).reservation_seq).toBe(3)
    }))

  it('retirer une part posée sur une case, puis la case et ses extras, réussit', () => annule(async () => {
    const p = await unePart()
    const s = await uneCase({ portion_id: p })
    await insere('meal_extra', { meal_slot_id: s.id, label: 'Pain', kcal: 120 })
    await c.query('delete from public.portion where id = $1', [p])
    expect(await laCase(s.id)).toMatchObject({ portion_id: null, version: 3 })
    expect((await c.query('delete from public.meal_slot where id = $1', [s.id])).rowCount).toBe(1)
    expect((await c.query('select 1 from public.meal_extra where meal_slot_id = $1', [s.id])).rowCount).toBe(0)
  }))
})

describe('les tables de la semaine', () => {
  const TABLES = ['meal_fill_setting', 'placement_state', 'week_operation', 'part_fate_pending', 'day_not_noted',
    'portion_taken_notice']

  it.each(TABLES)('aucun client n’écrit dans `%s` (42501)', table => annule(async () => {
    await enMembre(sam.userId)
    for (const ecriture of [`insert into public.${table} default values`, `update public.${table} set household_id = null`,
      `delete from public.${table}`]) {
      const sql = table === 'day_not_noted' ? ecriture.replace('household_id', 'day') : ecriture
      await c.query('savepoint ecriture')
      await expect(c.query(sql), sql).rejects.toMatchObject({ code: '42501' })
      await c.query('rollback to savepoint ecriture')
    }
  }))

  it('chacun lit et exporte ses réglages, ses jours non notés, ses opérations et ses avis ; le foyer, son placement et ses parts en attente',
    () => annule(async () => {
      const [partDeSam, partDuVoisin] = [await unePart(), await unePart('Chili', voisin.householdId)]
      const operation = (personne: string) => ({ id: crypto.randomUUID(), household_id: sam.householdId,
        person_id: personne, kind: 'placement', contenu: Buffer.alloc(32) })
      for (const personne of [sam.userId, lea]) {
        await insere('meal_fill_setting', { person_id: personne, household_id: sam.householdId, lunch: false, dinner: true },
          'person_id')
        await insere('day_not_noted', { person_id: personne, day: personne === lea ? '2026-11-14' : '2026-11-13',
          created_at: '2026-11-15T10:00:00Z' }, 'person_id')
        await insere('week_operation', operation(personne))
        await insere('portion_taken_notice', { id: crypto.randomUUID(), household_id: sam.householdId, owner_id: personne,
          taken_by: personne === lea ? sam.userId : lea, dish_id: crypto.randomUUID(), day: '2026-11-15',
          meal: 'diner', created_at: '2026-11-15T21:00:00Z' })
      }
      for (const foyer of [sam.householdId, voisin.householdId]) {
        await c.query(`insert into public.placement_state (household_id, answered_at) values ($1, '2026-11-15T10:00:00Z')
          on conflict (household_id) do nothing`, [foyer])
      }
      await insere('part_fate_pending', { portion_id: partDeSam, household_id: sam.householdId, person_id: sam.userId,
        day: '2026-11-15', meal: 'diner', created_at: '2026-11-15T21:00:00Z' }, 'portion_id')
      await insere('part_fate_pending', { portion_id: partDuVoisin, household_id: voisin.householdId,
        person_id: voisin.userId, day: '2026-11-15', meal: 'diner', created_at: '2026-11-15T21:00:00Z' }, 'portion_id')

      await enMembre(lea)
      const lit = async (sql: string) => (await c.query(sql)).rows.map(r => Object.values(r)[0])
      expect(await lit('select person_id from public.meal_fill_setting')).toEqual([lea])
      expect(await lit('select person_id from public.day_not_noted')).toEqual([lea])
      expect(await lit('select person_id from public.week_operation')).toEqual([lea])
      expect(await lit('select owner_id from public.portion_taken_notice')).toEqual([lea])
      expect(await lit('select household_id from public.placement_state')).toEqual([sam.householdId])
      expect(await lit('select portion_id from public.part_fate_pending')).toEqual([partDeSam])

      const { rows: [{ export: e }] } = await c.query('select public.export_my_data() as export')
      expect(e.meal_fill_settings.map((r: { person_id: string }) => r.person_id)).toEqual([lea])
      expect(e.days_not_noted.map((r: { day: string }) => r.day)).toEqual(['2026-11-14'])
      expect(e.week_operations).toEqual([expect.objectContaining({ kind: 'placement' })])
      expect(e.week_operations[0], 'l’empreinte du contenu n’apprend rien').not.toHaveProperty('contenu')
      expect(e.portion_taken_notices.map((r: { taken_by: string }) => r.taken_by)).toEqual([sam.userId])
      expect(e.placement_state.map((r: { household_id: string }) => r.household_id)).toEqual([sam.householdId])
      expect(e.part_fates_pending.map((r: { portion_id: string }) => r.portion_id)).toEqual([partDeSam])
    }))

  it('le remplissage de `placement_state` couvre tous les foyers, à l’heure de la bascule', () => annule(async () => {
    const migration = readFileSync(
      new URL('../../supabase/migrations/0271_la_case_et_ses_versions.sql', import.meta.url), 'utf8')
    const remplissage = migration.slice(migration.indexOf('-- remplissage : début'), migration.indexOf('-- remplissage : fin'))
    expect(remplissage).toMatch(/^-- remplissage : début[\s\S]*insert into public\.placement_state/)
    await c.query(`select set_config('popote.maintenant', '2026-11-15T17:30:00+01:00', true)`)
    await c.query('delete from public.placement_state')
    await c.query(remplissage)
    const { rows: [r] } = await c.query(`select
        (select count(*)::int from public.household h
          where not exists (select 1 from public.placement_state s where s.household_id = h.id)) as sans_ligne,
        (select array_agg(distinct answered_at) from public.placement_state) as heures`)
    expect(r.sans_ligne).toBe(0)
    expect(r.heures.map((h: Date) => h.toISOString())).toEqual(['2026-11-15T16:30:00.000Z'])
  }))
})

describe('la série', () => {
  it('l’index `meal_slot_note_par_personne` sert la lecture des repas notés d’une personne', () => annule(async () => {
    await c.query('set local enable_seqscan = off')
    const { rows } = await c.query(`explain select day from public.meal_slot
      where user_profile_id = '${sam.userId}' and state in ('mange', 'saute') and day >= date '2026-10-01'`)
    expect(rows.map(r => r['QUERY PLAN']).join('\n')).toContain('meal_slot_note_par_personne')
  }))
})
