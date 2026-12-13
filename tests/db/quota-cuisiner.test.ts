/**
 * Les quotas du mois de Cuisiner (migration 0267).
 *
 * Ce que le code Python ne peut pas prouver seul : les droits, et qu'aucun usage ne passe le plafond sous
 * cinquante lectures simultanées, sur de vraies connexions concurrentes comme plusieurs processus de l'API.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const MOIS = '2026-12-01'
const FONCTIONS = [
  'private.cuisiner_prend_un_quota(uuid, text, integer, date)',
  'private.cuisiner_rend_un_quota(uuid, text, date)',
]

let admin: pg.Client
const foyers: string[] = []
const ouvertes: pg.Client[] = []

async function foyer(): Promise<string> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `quota-${id.slice(0, 8)}`])
  foyers.push(id)
  return id
}

/** Une connexion qui agit comme l'API : le rôle `popote_api`, sans identité. */
async function commeLApi(): Promise<pg.Client> {
  const c = await connexion(URL_PG_ADMIN)
  ouvertes.push(c)
  return c
}

async function enApi<T>(c: pg.Client, requete: string, parametres: unknown[]): Promise<T> {
  await c.query('begin')
  try {
    await c.query('set local role popote_api')
    const { rows } = await c.query(requete, parametres)
    await c.query('commit')
    return rows[0] as T
  } catch (erreur) {
    await c.query('rollback')
    throw erreur
  }
}

type Verdict = { ok: boolean; used: number }

const prend = (c: pg.Client, f: string, kind: string, plafond: number, mois = MOIS) =>
  enApi<Verdict>(c, 'select * from private.cuisiner_prend_un_quota($1, $2, $3, $4)', [f, kind, plafond, mois])

const rend = (c: pg.Client, f: string, kind: string, mois = MOIS) =>
  enApi<unknown>(c, 'select private.cuisiner_rend_un_quota($1, $2, $3)', [f, kind, mois])

async function utilises(f: string, kind: string, mois = MOIS): Promise<number | undefined> {
  const { rows } = await admin.query(
    'select used from public.cook_quota where household_id = $1 and kind = $2 and month = $3', [f, kind, mois])
  return rows[0]?.used
}

beforeAll(async () => {
  admin = await connexion()
})

// Cinquante connexions par test : les garder jusqu'à la fin épuiserait les connexions de la base.
afterEach(async () => {
  await Promise.all(ouvertes.splice(0).map(c => c.end().catch(() => {})))
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.end()
})

describe('les droits', () => {
  it.each(['authenticated', 'service_role', 'anon', 'popote_internal'])('%s n’exécute aucune fonction du quota', async role => {
    for (const fonction of FONCTIONS) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', [role, fonction, 'execute'])
      expect(rows[0].peut, `${role} peut exécuter ${fonction}`).toBe(false)
    }
  })

  it('popote_api les exécute', async () => {
    for (const fonction of FONCTIONS) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', ['popote_api', fonction, 'execute'])
      expect(rows[0].peut, fonction).toBe(true)
    }
  })
})

describe('prendre et rendre', () => {
  it('compte jusqu’au plafond, puis refuse sans compter', async () => {
    const f = await foyer()
    const c = await commeLApi()

    const verdicts = [await prend(c, f, 'read', 2), await prend(c, f, 'read', 2), await prend(c, f, 'read', 2)]

    expect(verdicts).toEqual([{ ok: true, used: 1 }, { ok: true, used: 2 }, { ok: false, used: 2 }])
    expect(await utilises(f, 'read')).toBe(2)
  })

  it('chaque usage et chaque mois a son compteur', async () => {
    const f = await foyer()
    const c = await commeLApi()
    await prend(c, f, 'read', 1)

    expect(await prend(c, f, 'invent', 1)).toEqual({ ok: true, used: 1 })
    expect(await prend(c, f, 'read', 1, '2027-01-01')).toEqual({ ok: true, used: 1 })
    expect(await prend(c, f, 'read', 1)).toEqual({ ok: false, used: 1 })
  })

  it('un plafond nul refuse dès le premier', async () => {
    const f = await foyer()

    expect(await prend(await commeLApi(), f, 'ticket', 0)).toEqual({ ok: false, used: 0 })
  })

  it('rendre retire un usage, jamais sous zéro', async () => {
    const f = await foyer()
    const c = await commeLApi()
    await prend(c, f, 'read', 5)

    await rend(c, f, 'read')
    await rend(c, f, 'read')

    expect(await utilises(f, 'read')).toBe(0)
  })

  it('un usage inconnu ou un plafond négatif est refusé', async () => {
    const f = await foyer()
    const c = await commeLApi()

    await expect(prend(c, f, 'menu', 5)).rejects.toThrow(/cook_quota_kind_check/)
    await expect(prend(c, f, 'read', -1)).rejects.toThrow(/paramètre invalide/)
  })
})

describe('cinquante lectures simultanées', () => {
  it('pour un plafond de 40 : exactement 40 passent', async () => {
    const f = await foyer()
    const connexions = await Promise.all(Array.from({ length: 50 }, commeLApi))

    const verdicts = await Promise.all(connexions.map(c => prend(c, f, 'read', 40)))

    expect(verdicts.filter(v => v.ok)).toHaveLength(40)
    expect(new Set(verdicts.filter(v => v.ok).map(v => v.used))).toEqual(new Set(Array.from({ length: 40 }, (_, i) => i + 1)))
    expect(await utilises(f, 'read')).toBe(40)
  })
})
