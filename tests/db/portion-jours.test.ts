/**
 * La part et ses jours (plan Semaine et Frigo, W4, MS1 ; spec Semaine § 4.3, D2 à D8, I8).
 *
 * `due_on` est le jour AVANT lequel la part se mange (le jour nommé est exclu), compté en jours de Paris :
 * jamais en heures, pour qu'un jour de 23 ou 25 h ne décale rien. Les déclencheurs le posent quand
 * l'ancienne appli écrit `portion` comme avant ; `version` ne bouge que si la ligne change.
 *
 * Chaque cas tourne dans une transaction annulée, à l'heure posée par `popote.maintenant`.
 */
import { readFileSync } from 'node:fs'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { makeActor, type Actor } from './helpers/db'
import { commeLui, connexion, URL_PG_ADMIN } from './helpers/pg'

let c: pg.Client
let foyer: string

beforeAll(async () => { c = await connexion() })
afterAll(async () => { await c.end() })

async function aLHeure(instant: string, f: () => Promise<void>) {
  await c.query('begin')
  try {
    await c.query(`select set_config('popote.maintenant', $1, true)`, [instant])
    foyer = (await c.query(`insert into public.household (name) values ('foyer-jours') returning id`)).rows[0].id
    await f()
  } finally { await c.query('rollback') }
}

const COLONNES = `id, version, reservation_seq, dish_id, cooked_on::text, due_on::text, taken_out_on::text,
  discarded_at, state_before_discard, state, location`

async function pose(champs: Record<string, unknown>) {
  const ligne = { household_id: foyer, label: 'Lasagnes', grams: 400, kcal: 480, protein_g: 31, fiber_g: 4,
    carb_g: 40, fat_g: 20, ...champs }
  const noms = Object.keys(ligne)
  const { rows: [p] } = await c.query(
    `insert into public.portion (${noms.join(', ')}) values (${noms.map((_, i) => `$${i + 1}`).join(', ')})
     returning ${COLONNES}`, Object.values(ligne))
  return p
}

async function change(id: string, champs: Record<string, unknown>) {
  const noms = Object.keys(champs)
  const { rows: [p] } = await c.query(
    `update public.portion set ${noms.map((n, i) => `${n} = $${i + 2}`).join(', ')} where id = $1
     returning ${COLONNES}`, [id, ...Object.values(champs)])
  return p
}

async function plusTard(instant: string) {
  await c.query(`select set_config('popote.maintenant', $1, true)`, [instant])
}

describe('le jour limite, compté en jours de Paris', () => {
  it('le tableau « jour par jour » : cuit dimanche, à manger avant jeudi', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ prepared_at: '2026-11-15T12:00:00+01:00' })
      expect(p.cooked_on).toBe('2026-11-15')
      expect(p.due_on).toBe('2026-11-19')
    }))

  it('sortie du congélateur lundi : à manger avant mercredi, le jour de la sortie retenu', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ location: 'congelateur', frozen_at: '2026-11-01T12:00:00+01:00',
        prepared_at: '2026-11-01T12:00:00+01:00' })
      await plusTard('2026-11-16T08:00:00+01:00')
      const sortie = await change(p.id, { location: 'frigo' })
      expect(sortie.state).toBe('decongelee')
      expect(sortie.taken_out_on).toBe('2026-11-16')
      expect(sortie.due_on).toBe('2026-11-18')
    }))

  it.each([
    ['congelée le 15/11', '2026-11-15T12:00:00+01:00', '2027-02-13'],
    ['congelée le 25/10, jour de 25 h : à jeter le 23/01 à 0 h', '2026-10-25T20:00:00+01:00', '2027-01-23'],
  ])('%s', (_, congeleLe, attendu) =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ location: 'congelateur', frozen_at: congeleLe, prepared_at: congeleLe })
      expect(p.due_on).toBe(attendu)
    }))

  it.each([
    ['cuite jeudi 22/10, avant le jour de 25 h', '2026-10-22T20:00:00+02:00', '2026-10-22', '2026-10-26'],
    ['cuite vendredi 26/03/2027, avant le jour de 23 h', '2027-03-26T20:00:00+01:00', '2027-03-26', '2027-03-30'],
    ['fin de mois', '2026-10-29T12:00:00+01:00', '2026-10-29', '2026-11-02'],
    ['29 février', '2028-02-29T12:00:00+01:00', '2028-02-29', '2028-03-04'],
    ['créée à 23 h 30 UTC, déjà le lendemain à Paris', '2026-11-14T23:30:00Z', '2026-11-15', '2026-11-19'],
  ])('%s', (_, cuiteLe, jour, attendu) =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ prepared_at: cuiteLe })
      expect(p.cooked_on).toBe(jour)
      expect(p.due_on).toBe(attendu)
    }))

  it('sortie samedi 24/10, la veille du jour de 25 h : à manger avant lundi', () =>
    aLHeure('2026-10-24T09:00:00+02:00', async () => {
      const p = await pose({ location: 'congelateur', frozen_at: '2026-10-01T12:00:00+02:00',
        prepared_at: '2026-10-01T12:00:00+02:00' })
      expect((await change(p.id, { location: 'frigo' })).due_on).toBe('2026-10-26')
    }))

  it('une part qui naît décongelée est sortie le jour où elle naît', () =>
    aLHeure('2026-11-16T08:00:00+01:00', async () => {
      const p = await pose({ state: 'decongelee', prepared_at: '2026-11-01T12:00:00+01:00' })
      expect(p.taken_out_on).toBe('2026-11-16')
      expect(p.due_on).toBe('2026-11-18')
    }))

  it('une part recongelée puis ressortie prend le jour de CETTE sortie', () =>
    aLHeure('2026-11-12T09:00:00+01:00', async () => {
      const p = await pose({ location: 'congelateur', frozen_at: '2026-11-01T12:00:00+01:00',
        prepared_at: '2026-11-01T12:00:00+01:00' })
      expect((await change(p.id, { location: 'frigo' })).taken_out_on).toBe('2026-11-12')
      await change(p.id, { location: 'congelateur' })
      await plusTard('2026-11-20T09:00:00+01:00')
      const ressortie = await change(p.id, { location: 'frigo' })
      expect(ressortie.taken_out_on).toBe('2026-11-20')
      expect(ressortie.due_on).toBe('2026-11-22')
    }))
})

describe('une date donnée est inclusive (I8b)', () => {
  it.each([
    ['à la dernière seconde du 20/11', '2026-11-20T23:59:59+01:00', '2026-11-21'],
    ['à minuit, fin du 20/11', '2026-11-21T00:00:00+01:00', '2026-11-21'],
    ['au début du 20/11', '2026-11-20T00:00:00+01:00', '2026-11-20'],
  ])('un emballage « jusqu’au » %s', (_, expire, attendu) =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ source: 'achete', expires_at: expire })
      expect(p.due_on).toBe(attendu)
    }))

  it('l’ancienne appli qui corrige `expires_at` seul met `due_on` à jour', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ prepared_at: '2026-11-15T12:00:00+01:00' })
      expect((await change(p.id, { expires_at: '2026-11-25T23:59:59+01:00' })).due_on).toBe('2026-11-26')
    }))

  it('un fait qui change recalcule le jour, une date posée par l’écrivain est gardée', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ prepared_at: '2026-11-15T12:00:00+01:00' })
      expect((await change(p.id, { cooked_on: '2026-11-14' })).due_on).toBe('2026-11-18')
      expect((await change(p.id, { cooked_on: '2026-11-13', due_on: '2026-11-30' })).due_on).toBe('2026-11-30')
    }))
})

describe('le plat, le jeté', () => {
  it('les parts d’une même cuisson partagent un plat, une autre cuisson en a un autre', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const a = await pose({ prepared_at: '2026-11-15T12:00:00+01:00' })
      const b = await pose({ prepared_at: '2026-11-15T19:00:00+01:00' })
      const autre = await pose({ prepared_at: '2026-11-14T12:00:00+01:00' })
      expect(a.dish_id).toBe(b.dish_id)
      expect(autre.dish_id).not.toBe(a.dish_id)
    }))

  it('le plat d’une cuisson ne dépend pas du format des dates de la connexion', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const iso = await pose({ prepared_at: '2026-11-15T12:00:00+01:00' })
      await c.query(`set local datestyle = 'German'`)
      const allemand = await pose({ prepared_at: '2026-11-15T19:00:00+01:00' })
      expect(allemand.dish_id).toBe(iso.dish_id)
    }))

  it('jeter pose l’heure du jet et l’état d’avant ; reprendre les efface', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ location: 'congelateur', frozen_at: '2026-11-01T12:00:00+01:00' })
      const sortie = await change(p.id, { location: 'frigo' })
      const jetee = await change(sortie.id, { state: 'jetee' })
      expect(new Date(jetee.discarded_at).toISOString()).toBe('2026-11-15T16:30:00.000Z')
      expect(jetee.state_before_discard).toBe('decongelee')
      const reprise = await change(p.id, { state: 'decongelee' })
      expect(reprise.discarded_at).toBeNull()
      expect(reprise.state_before_discard).toBeNull()
    }))
})

describe('la version', () => {
  it('ne bouge pas sans changement, bouge d’un avec, et aucun client ne la fixe', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const p = await pose({ version: 50 })
      expect(p.version).toBe(1)
      expect((await change(p.id, { label: 'Lasagnes' })).version).toBe(1)
      expect((await change(p.id, { label: 'Lasagnes du dimanche' })).version).toBe(2)
      expect((await change(p.id, { version: 99 })).version).toBe(2)
      expect((await change(p.id, { reservation_seq: 1 })).version).toBe(3)
    }))

  it('les déclencheurs passent dans l’ordre : donnée, ancienne péremption, jours, version', async () => {
    const { rows } = await c.query(`select tgname from pg_trigger
      where tgrelid = 'public.portion'::regclass and not tgisinternal and tgname like 'portion\\_%' order by tgname`)
    const noms = rows.map(r => r.tgname as string)
    const rang = (n: string) => noms.indexOf(n)
    expect(rang('portion_a_avant_le_donnee')).toBeGreaterThanOrEqual(0)
    expect(rang('portion_a_avant_le_donnee')).toBeLessThan(rang('portion_peremption'))
    expect(rang('portion_peremption')).toBeLessThan(rang('portion_z_avant_le'))
    expect(rang('portion_z_avant_le')).toBe(noms.length - 2)
    expect(rang('portion_zz_version')).toBe(noms.length - 1)
  })
})

describe('les gardes de Cuisiner', () => {
  it.each([
    ['2026-11-15', true], ['2026-11-12', true], ['2026-11-11', false], ['2026-11-16', false],
  ])('« Cuit le » %s : %s', (jour, acceptable) =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const { rows: [r] } = await c.query('select private.cuisson_acceptable($1) as ok', [jour])
      expect(r.ok).toBe(acceptable)
    }))

  it.each([
    [true, '2026-11-17', 'yes'], [false, '2026-11-17', 'no'], [null, '2026-11-17', 'check'],
    [true, '2026-11-18', 'no'],
  ])('recette congelable %s, aujourd’hui %s : %s', (congelable, aujourdhui, attendu) =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const recette = (await c.query(`insert into public.recipe (title, freezable) values ('Curry', $1)
        returning id`, [congelable])).rows[0].id
      const { rows: [r] } = await c.query(
        `select private.congelabilite_du_plat($1, '2026-11-15', $2) as v`, [recette, aujourdhui])
      expect(r.v).toBe(attendu)
    }))

  it('sans recette, la congélabilité est « à vérifier » jusqu’à cuisson + 2 jours', () =>
    aLHeure('2026-11-15T17:30:00+01:00', async () => {
      const { rows: [r] } = await c.query(`select private.congelabilite_du_plat(null, '2026-11-15', '2026-11-17') as a,
        private.congelabilite_du_plat(null, '2026-11-15', '2026-11-18') as b`)
      expect([r.a, r.b]).toEqual(['check', 'no'])
    }))
})

describe('l’ancienne appli, qui écrit `portion` en `authenticated`', () => {
  let sam: Actor
  beforeAll(async () => { sam = await makeActor('jours-sam') })

  it('insère, sort et jette une part ; les déclencheurs posent les jours sans rien lui refuser', async () => {
    await commeLui(c, sam.userId)
    try {
      await c.query(`select set_config('popote.maintenant', '2026-11-16T08:00:00+01:00', true)`)
      const { rows: [p] } = await c.query(`insert into public.portion (household_id, label, grams, kcal, protein_g,
        fiber_g, carb_g, fat_g, location, frozen_at, prepared_at) values ($1, 'Chili', 350, 520, 28, 6, 50, 12,
        'congelateur', '2026-11-01T12:00:00+01:00', '2026-11-01T12:00:00+01:00') returning id, due_on::text`,
      [sam.householdId])
      expect(p.due_on).toBe('2027-01-30')
      const { rows: [s] } = await c.query(`update public.portion set location = 'frigo' where id = $1
        returning due_on::text, taken_out_on::text, version`, [p.id])
      expect(s).toEqual({ due_on: '2026-11-18', taken_out_on: '2026-11-16', version: 2 })
      const { rows: [j] } = await c.query(`update public.portion set state = 'jetee' where id = $1
        returning state_before_discard`, [p.id])
      expect(j.state_before_discard).toBe('decongelee')
      const { rows: verrous } = await c.query(`select locktype, mode from pg_locks
        where pid = pg_backend_pid() and (locktype = 'advisory' or mode not in
          ('AccessShareLock', 'RowShareLock', 'RowExclusiveLock', 'ExclusiveLock'))`)
      expect(verrous, 'les déclencheurs ne prennent aucun verrou à eux').toEqual([])
    } finally { await c.query('rollback') }
  })
})

describe('les parts écrites avant la migration', () => {
  /* Le remplissage de MS1, rejoué tel quel sur des lignes écrites sans les déclencheurs neufs : la
     réplication les éteint (superutilisateur seul), comme une ligne née avant la migration. */
  const remplissage = () => {
    const migration = readFileSync(
      new URL('../../supabase/migrations/0270_la_part_ses_jours.sql', import.meta.url), 'utf8')
    return migration.slice(migration.indexOf('-- remplissage : début'), migration.indexOf('-- remplissage : fin'))
  }
  let s: pg.Client
  beforeAll(async () => { s = await connexion(URL_PG_ADMIN) })
  afterAll(async () => { await s.end() })

  it('reçoivent un jour de cuisson, un plat, une sortie, un jour limite et l’heure du jet', async () => {
    const sql = remplissage()
    expect(sql).toMatch(/^-- remplissage : début[\s\S]*update public\.portion/)
    await s.query('begin')
    try {
      await s.query(`set local session_replication_role = replica`)
      const h = (await s.query(`insert into public.household (name) values ('avant') returning id`)).rows[0].id
      const ancienne = async (nom: string, champs: string, valeurs: string) => (await s.query(
        `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, ${champs})
         values ($1, $2, 400, 480, 31, 4, 40, 20, ${valeurs}) returning id`, [h, nom])).rows[0].id as string
      const ids = {
        calculee: await ancienne('calculée', 'prepared_at, expires_at',
          `'2026-11-15T12:00:00+01:00', '2026-11-19T12:00:00+01:00'`),
        donnee: await ancienne('donnée', 'prepared_at, expires_at, source',
          `'2026-11-15T12:00:00+01:00', '2026-11-25T23:59:59+01:00', 'achete'`),
        congelee: await ancienne('congelée', 'prepared_at, location, frozen_at, expires_at',
          `'2026-11-15T12:00:00+01:00', 'congelateur', '2026-11-15T12:00:00+01:00', '2027-02-13T12:00:00+01:00'`),
        decongelee: await ancienne('décongelée', 'prepared_at, state, expires_at',
          `'2026-11-01T12:00:00+01:00', 'decongelee', '2026-11-17T10:00:00+01:00'`),
        sansJournal: await ancienne('décongelée sans journal', 'prepared_at, state, expires_at',
          `'2026-11-01T12:00:00+01:00', 'decongelee', '2026-11-17T10:00:00+01:00'`),
        jetee: await ancienne('jetée', 'prepared_at, state, expires_at',
          `'2026-11-10T12:00:00+01:00', 'jetee', '2026-11-14T12:00:00+01:00'`),
        jeteeSansJournal: await ancienne('jetée sans journal', 'prepared_at, state, expires_at, created_at',
          `'2026-11-10T12:00:00+01:00', 'jetee', '2026-11-14T12:00:00+01:00', '2026-11-10T13:00:00+01:00'`),
      }
      for (const [id, kind, at] of [[ids.decongelee, 'decongelee', '2026-11-16T10:00:00+01:00'],
        [ids.jetee, 'decongelee', '2026-11-11T10:00:00+01:00'], [ids.jetee, 'jetee', '2026-11-14T21:00:00+01:00']]) {
        await s.query(`insert into public.portion_event (portion_id, household_id, kind, at) values ($1, $2, $3, $4)`,
          [id, h, kind, at])
      }
      await s.query(sql)
      const { rows } = await s.query(`select label, version, cooked_on::text, due_on::text, taken_out_on::text,
        discarded_at, dish_id is not null as plat from public.portion where household_id = $1`, [h])
      const lue = (nom: string) => rows.find(r => r.label === nom)
      expect(lue('calculée')).toMatchObject({ cooked_on: '2026-11-15', due_on: '2026-11-19', plat: true })
      expect(lue('donnée')!.due_on, 'une date d’emballage est gardée, inclusive').toBe('2026-11-26')
      expect(lue('congelée')!.due_on).toBe('2027-02-13')
      expect(lue('décongelée')).toMatchObject({ taken_out_on: '2026-11-16', due_on: '2026-11-18' })
      expect(lue('décongelée sans journal')).toMatchObject({ taken_out_on: '2026-11-16', due_on: '2026-11-18' })
      expect(new Date(lue('jetée')!.discarded_at).toISOString()).toBe('2026-11-14T20:00:00.000Z')
      expect(new Date(lue('jetée sans journal')!.discarded_at).toISOString()).toBe('2026-11-10T12:00:00.000Z')
      expect(lue('calculée')!.discarded_at).toBeNull()
    } finally { await s.query('rollback') }
  })
})
