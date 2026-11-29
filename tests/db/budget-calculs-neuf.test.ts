/**
 * Les règles de calcul du Budget (migration 0156), rejouées depuis les rôles de l'API.
 *
 * Les chiffres sont ceux de la spec (Sam 2 600 €, Léa 1 400 €, 1 062,40 € de charges à deux). La preuve
 * par tirages est dans `tests/integration/test_budget_calculs.py` ; ici : les nombres d'or, et qui peut
 * appeler quoi.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion } from './helpers/pg'

let c: pg.Client
beforeAll(async () => { c = await connexion() })
afterAll(async () => { await c.end() })

async function commeRole<T>(role: string, requete: string): Promise<T[]> {
  await c.query('begin')
  try {
    await c.query(`set local role ${role}`)
    return (await c.query(requete)).rows as T[]
  } finally {
    await c.query('rollback')
  }
}

const un = async <T>(role: string, requete: string) => (await commeRole<T>(role, requete))[0]

describe('les parts, la mensualité, le gardé', () => {
  it('répartit 1 062,40 € selon les revenus et moitié-moitié, l’écart va au coussin', async () => {
    const { parts } = await un<{ parts: string[] }>('authenticated',
      `select public.budget_repartit(106240, array[260000, 140000], 'haut') as parts`)
    expect(parts.map(Number)).toEqual([69100, 37200])
    const moitie = await un<{ parts: string[] }>('authenticated',
      `select public.budget_repartit(106240, array[1, 1], 'haut') as parts`)
    expect(moitie.parts.map(Number)).toEqual([53200, 53200])
  })

  it('arrondit la mensualité au centime supérieur : 100 € par an donnent 8,34 €', async () => {
    const r = await un<{ a: string, b: string, c: string }>('authenticated',
      `select public.budget_mensualise(24000, 'quarter') as a, public.budget_mensualise(90000, 'year') as b,
              public.budget_mensualise(10000, 'year') as c`)
    expect([r.a, r.b, r.c].map(Number)).toEqual([8000, 7500, 834])
  })

  it('garde la copropriété : 80, 160 puis 240 €, et la charge posée en décembre manque 80 €', async () => {
    const mois = await commeRole<{ g: string }>('authenticated',
      `select public.budget_garde_du_mois(24000, 'quarter', 1, m) as g from unnest(array[11, 12, 1, 2]) as m`)
    expect(mois.map(l => Number(l.g))).toEqual([8000, 16000, 24000, 8000])
    const manque = await un<{ m: string }>('authenticated',
      `select public.budget_manque_d_echeance(24000, 'quarter', '2026-12-01', '2027-01-01') as m`)
    expect(Number(manque.m)).toBe(8000)
  })
})

describe('pour finir le mois, le virement, le point', () => {
  it('299 € et 16 € par jour : l’exemple de la spec', async () => {
    const r = await un<{ amount_cents: string, per_day_cents: string }>('authenticated',
      `select * from public.budget_finir_le_mois(37930, 0, 8000, 0, 0, 18)`)
    expect([Number(r.amount_cents), Number(r.per_day_cents)]).toEqual([29900, 1600])
  })

  it('retranche le coussin, l’en-attente et le mis de côté', async () => {
    const r = await un<{ amount_cents: string, per_day_cents: string }>('authenticated',
      `select * from public.budget_finir_le_mois(37930, 3000, 8000, 60, 6000, 18)`)
    expect([Number(r.amount_cents), Number(r.per_day_cents)]).toEqual([20800, 1100])
  })

  it('dit « Il manque 42 € » sous zéro, sans « par jour »', async () => {
    const r = await un<{ amount_cents: string, per_day_cents: string | null }>('authenticated',
      `select * from public.budget_finir_le_mois(-4150, 0, 0, 0, 0, 10)`)
    expect([Number(r.amount_cents), r.per_day_cents]).toEqual([-4200, null])
  })

  it('verse 588,60 € après 102,40 € d’avances, et reporte 109 € quand l’avance dépasse', async () => {
    const r = await un<{ amount_cents: string, carry_out_cents: string }>('authenticated',
      `select * from public.budget_virement(69100, 0, 0, 10240, 0)`)
    expect([Number(r.amount_cents), Number(r.carry_out_cents)]).toEqual([58860, 0])
    const report = await un<{ amount_cents: string, carry_out_cents: string }>('authenticated',
      `select * from public.budget_virement(69100, 0, 0, 80000, 0)`)
    expect([Number(report.amount_cents), Number(report.carry_out_cents)]).toEqual([0, 10900])
  })

  it('range le point : 60 € de reste, 48 € de manque ; le reste se rend à l’euro inférieur', async () => {
    const reste = await un<{ leftover_cents: string, shortfall_cents: string }>('authenticated',
      `select * from public.budget_point(12000, 6000)`)
    expect([Number(reste.leftover_cents), Number(reste.shortfall_cents)]).toEqual([6000, 0])
    const manque = await un<{ leftover_cents: string, shortfall_cents: string }>('authenticated',
      `select * from public.budget_point(10000, 14800)`)
    expect([Number(manque.leftover_cents), Number(manque.shortfall_cents)]).toEqual([0, 4800])
    const parts = await un<{ parts: string[], ecart_au_coussin: string }>('authenticated',
      `select * from public.budget_parts_du_reste(6100, array[65, 35], 'bas')`)
    expect(parts.parts.map(Number)).toEqual([3900, 2100])
    expect(Number(parts.ecart_au_coussin)).toBe(100)
  })

  it('prépare le 29, ou le 28 en février d’une année ordinaire', async () => {
    const r = await commeRole<{ j: string }>('authenticated',
      `select to_char(public.budget_jour_de_preparation(m::date), 'YYYY-MM-DD') as j
         from unnest(array['2026-11-01', '2027-02-10', '2028-02-01']) as m`)
    expect(r.map(l => l.j)).toEqual(['2026-11-29', '2027-02-28', '2028-02-29'])
  })
})

describe('qui peut appeler', () => {
  it('refuse anon, accepte authenticated et service_role', async () => {
    await expect(commeRole('anon', `select public.budget_mensualise(100, 'month')`)).rejects.toThrow(/permission denied/)
    for (const role of ['authenticated', 'service_role']) {
      expect((await un<{ v: string }>(role, `select public.budget_mensualise(100, 'month') as v`)).v).toBeDefined()
    }
  })

  it('refuse une entrée hors du domaine avant tout calcul', async () => {
    await expect(commeRole('authenticated', `select public.budget_mensualise(10000000001, 'month')`))
      .rejects.toMatchObject({ code: '23514' })
  })
})
