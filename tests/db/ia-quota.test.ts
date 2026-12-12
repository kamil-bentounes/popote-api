/**
 * Le compteur de dépense de l'assistant (migration 0310).
 *
 * Ce que le code Python ne peut pas prouver seul : les droits, l'atomicité sous
 * cinquante appels simultanés, l'ordre des verrous, la fenêtre de 6 h de Paris
 * et le taux de change en ajout seulement. Les appels passent par de vraies
 * connexions concurrentes, comme le feraient plusieurs processus de l'API.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { attends, commeLui, connexion, suivie, URL_PG_ADMIN } from './helpers/pg'

const JOUR = 1_000_000
const PAR_PERSONNE = 600_000

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []
const reglagesDOrigine = new Map<string, unknown>()
const ouvertes: pg.Client[] = []

async function foyer(): Promise<string> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `quota-${id.slice(0, 8)}`])
  foyers.push(id)
  return id
}

async function personne(foyerId: string): Promise<string> {
  const id = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `quota-${id.slice(0, 6)}`])
  return id
}

async function pose(cle: string, valeur: unknown) {
  if (!reglagesDOrigine.has(cle)) {
    const { rows } = await admin.query('select value from public.instance_setting where key = $1', [cle])
    reglagesDOrigine.set(cle, rows[0]?.value ?? null)
  }
  await admin.query(`insert into public.instance_setting (key, value) values ($1, $2)
                     on conflict (key) do update set value = excluded.value`, [cle, JSON.stringify(valeur)])
}

/**
 * Une connexion qui agit comme l'API : le rôle `popote_api`, sans identité. `postgres` n'a pas le droit de
 * prendre ce rôle (il n'en est que l'administrateur) : le superutilisateur local le prend pour la transaction.
 */
async function commeLApi(): Promise<pg.Client> {
  const c = await connexion(URL_PG_ADMIN)
  ouvertes.push(c)
  return c
}

type Verdict = { ok: boolean; reservation: string | null; cause: string | null; retour_a: Date | null }

async function reserve(c: pg.Client, foyerId: string, personneId: string, micros: number): Promise<Verdict> {
  await c.query('begin')
  try {
    await c.query('set local role popote_api')
    const { rows } = await c.query('select * from private.ia_reserve($1, $2, $3)', [foyerId, personneId, micros])
    await c.query('commit')
    return rows[0] as Verdict
  } catch (erreur) {
    await c.query('rollback')
    throw erreur
  }
}

/** Le début de la fenêtre courante, tel que la base le calcule. */
async function fenetres() {
  const { rows } = await admin.query('select * from private.ia_fenetres(public.maintenant())')
  return rows[0] as { debut_jour: Date; fin_jour: Date; debut_mois: Date; fin_mois: Date }
}

async function ligne(portee: string, foyerId: string | null, personneId: string | null, debut: Date) {
  const { rows } = await admin.query(
    `select consomme_microusd::bigint as consomme, reserve_microusd::bigint as reserve from public.ia_quota
      where portee = $1 and household_id is not distinct from $2 and person_id is not distinct from $3 and debut = $4`,
    [portee, foyerId, personneId, debut])
  return rows[0] ? { consomme: Number(rows[0].consomme), reserve: Number(rows[0].reserve) } : undefined
}

/** Un plafond global qui laisse exactement `reste` µ$ au-dessus de ce que le mois a déjà pris. */
async function laisseAuGlobal(reste: number) {
  const { debut_mois } = await fenetres()
  const global = await ligne('global_mois', null, null, debut_mois)
  const pris = (global?.consomme ?? 0) + (global?.reserve ?? 0)
  await pose('llm_global_monthly_cap_eur', { amount: (pris + reste) / 1_000_000 })
}

beforeAll(async () => {
  admin = await connexion()
  await pose('assistant_actif', { enabled: true })
  await pose('ia_solde_prepaye_microusd', { amount: 1_000_000_000_000 })
  await pose('ia_plafond_jour_microusd', { amount: JOUR })
})

beforeEach(async () => {
  await laisseAuGlobal(1_000_000_000)
})

// Cinquante connexions par test : les garder jusqu'à la fin épuiserait les connexions de la base.
afterEach(async () => {
  await Promise.all(ouvertes.splice(0).map(c => c.end().catch(() => {})))
})

afterAll(async () => {
  for (const [cle, valeur] of reglagesDOrigine) {
    if (valeur === null) await admin.query('delete from public.instance_setting where key = $1', [cle])
    else await admin.query('update public.instance_setting set value = $2 where key = $1', [cle, JSON.stringify(valeur)])
  }
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les droits', () => {
  const fonctions = ['private.ia_reserve(uuid, uuid, bigint)', 'private.ia_regle(uuid, bigint)']

  it.each(['authenticated', 'service_role', 'anon', 'popote_internal'])('%s n’exécute aucune fonction du quota', async role => {
    for (const fonction of fonctions) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', [role, fonction, 'execute'])
      expect(rows[0].peut, `${role} peut exécuter ${fonction}`).toBe(false)
    }
  })

  it('popote_api les exécute, et rien d’autre que ces deux-là', async () => {
    for (const fonction of fonctions) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', ['popote_api', fonction, 'execute'])
      expect(rows[0].peut, fonction).toBe(true)
    }
    // L'expiration est l'affaire de pg_cron, qui l'exécute en propriétaire.
    for (const interne of ['private.ia_fenetres(timestamptz)', 'private.ia_taux_courant(timestamptz)',
      'private.efface_ia_quota(uuid)', 'private.ia_reserve_expirees()']) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', ['popote_api', interne, 'execute'])
      expect(rows[0].peut, interne).toBe(false)
    }
  })

  it.each(['authenticated', 'anon', 'service_role', 'popote_api', 'popote_internal'])(
    '%s ne lit ni n’écrit aucune table du quota', async role => {
      for (const table of ['public.ia_quota', 'public.ia_reservation', 'public.ia_taux_change']) {
        for (const droit of ['select', 'insert', 'update', 'delete']) {
          const { rows } = await admin.query('select has_table_privilege($1, $2, $3) as peut', [role, table, droit])
          expect(rows[0].peut, `${role} ${droit} ${table}`).toBe(false)
        }
      }
    })

  it('la sécurité des lignes est forcée sur les trois tables', async () => {
    const { rows } = await admin.query(
      `select relname, relrowsecurity, relforcerowsecurity from pg_class
        where oid in ('public.ia_quota'::regclass, 'public.ia_reservation'::regclass, 'public.ia_taux_change'::regclass)`)
    expect(rows).toHaveLength(3)
    for (const r of rows) expect([r.relname, r.relrowsecurity, r.relforcerowsecurity]).toEqual([r.relname, true, true])
  })
})

describe('le taux de change', () => {
  it('la ligne de départ : version 1, 1,00, valable depuis le 13/11/2026', async () => {
    const { rows } = await admin.query('select version, usd_par_eur::text, valable_depuis from public.ia_taux_change where version = 1')
    expect(rows[0]).toEqual({ version: 1, usd_par_eur: '1.000000', valable_depuis: new Date('2026-11-12T23:00:00Z') })
  })

  it('le taux courant est le plus récent déjà valable', async () => {
    await admin.query('begin')
    try {
      await admin.query(`insert into public.ia_taux_change (version, usd_par_eur, valable_depuis) values
        (900001, 1.10, '2026-12-01T00:00:00Z'), (900002, 1.20, '2099-01-01T00:00:00Z')`)
      const avant = await admin.query(`select * from private.ia_taux_courant('2026-11-30T23:59:59Z')`)
      const apres = await admin.query(`select * from private.ia_taux_courant('2026-12-01T00:00:00Z')`)
      const loin = await admin.query(`select * from private.ia_taux_courant('2099-01-01T00:00:00Z')`)
      const trop_tot = await admin.query(`select * from private.ia_taux_courant('2026-11-12T22:59:59Z')`)
      expect(avant.rows[0].version).toBe(1)
      expect([apres.rows[0].version, apres.rows[0].usd_par_eur]).toEqual([900001, '1.100000'])
      expect(loin.rows[0].version).toBe(900002)
      expect(trop_tot.rows).toHaveLength(0)
    } finally {
      await admin.query('rollback')
    }
  })

  it.each([
    ['update public.ia_taux_change set usd_par_eur = 2 where version = 1'],
    ['delete from public.ia_taux_change where version = 1'],
    ['truncate public.ia_taux_change cascade'],
  ])('ajout seulement : « %s » est refusé', async instruction => {
    await admin.query('begin')
    try {
      await expect(admin.query(instruction)).rejects.toThrow(/ajout seulement/)
    } finally {
      await admin.query('rollback')
    }
  })

  it('un taux n’est ni nul ni négatif', async () => {
    await admin.query('begin')
    try {
      await expect(admin.query(`insert into public.ia_taux_change (version, usd_par_eur, valable_depuis)
        values (900003, 0, now())`)).rejects.toThrow(/check/)
    } finally {
      await admin.query('rollback')
    }
  })
})

describe('le solde prépayé', () => {
  it('un membre lit les réglages de l’instance, pas le solde : il dirait quand les autres foyers dépensent', async () => {
    const f = await foyer()
    const p = await personne(f)
    const c = await connexion()
    ouvertes.push(c)
    await commeLui(c, p)
    const { rows } = await c.query(`select key from public.instance_setting
                                     where key in ('ia_solde_prepaye_microusd', 'assistant_actif')`)
    await c.query('rollback')

    expect(rows.map(r => r.key)).toEqual(['assistant_actif'])
  })
})

describe('le taux appliqué aux plafonds en euros', () => {
  /** Dans une transaction qu'on annule : un taux posé ne s'efface plus. */
  async function dansUneTransaction(f: () => Promise<void>) {
    await admin.query('begin')
    try { await f() } finally { await admin.query('rollback') }
  }

  async function reserveIci(foyerId: string, personneId: string, micros: number): Promise<Verdict> {
    const { rows } = await admin.query('select * from private.ia_reserve($1, $2, $3)', [foyerId, personneId, micros])
    return rows[0] as Verdict
  }

  it('le plafond du mois suit le taux le plus récent, et la réservation garde sa version', async () => {
    const f = await foyer()
    const p = await personne(f)
    await dansUneTransaction(async () => {
      await admin.query(`insert into public.ia_taux_change (version, usd_par_eur, valable_depuis)
                         values (900010, 0.5, public.maintenant() - interval '1 second')`)
      await admin.query('update public.household set llm_monthly_cap_eur = 0.04 where id = $1', [f])

      const juste = await reserveIci(f, p, 20_000)
      const deTrop = await reserveIci(f, p, 1)

      expect(juste.ok).toBe(true)
      expect(deTrop).toMatchObject({ ok: false, cause: 'month' })
      const { rows } = await admin.query('select taux_version from public.ia_reservation where id = $1', [juste.reservation])
      expect(rows[0].taux_version).toBe(900010)
    })
  })

  it('aucun taux valable : un appel payant est refusé, un appel gratuit passe', async () => {
    const f = await foyer()
    const p = await personne(f)
    await dansUneTransaction(async () => {
      await admin.query(`select set_config('popote.maintenant', '2026-11-01T12:00:00Z', true)`)

      await expect(reserveIci(f, p, 1)).rejects.toThrow(/aucun taux de change/)
      await admin.query('rollback')
      await admin.query('begin')
      await admin.query(`select set_config('popote.maintenant', '2026-11-01T12:00:00Z', true)`)
      expect(await reserveIci(f, p, 0)).toMatchObject({ ok: true, reservation: null })
    })
  })

  it('sans maximum du foyer, un appel payant lève au lieu de laisser le foyer fixer son plafond', async () => {
    const f = await foyer()
    const p = await personne(f)
    await dansUneTransaction(async () => {
      await admin.query("delete from public.instance_setting where key = 'ia_plafond_foyer_max_eur'")
      await admin.query('update public.household set llm_monthly_cap_eur = 1000 where id = $1', [f])

      await expect(reserveIci(f, p, 1)).rejects.toThrow(/ia_plafond_foyer_max_eur/)
    })
  })

  it('au changement de mois, le solde compte encore les réservations en vol du mois fini', async () => {
    const f = await foyer()
    const p = await personne(f)
    await dansUneTransaction(async () => {
      await admin.query(`update public.instance_setting set value = jsonb_build_object('amount',
                           (select coalesce(sum(montant_microusd), 0) from public.ia_reservation
                             where regle_le is null) + 10000)
                          where key = 'ia_solde_prepaye_microusd'`)
      // 05:59 puis 06:00 à Paris, le 1er février : deux mois différents.
      await admin.query(`select set_config('popote.maintenant', '2027-02-01T04:59:00Z', true)`)
      expect(await reserveIci(f, p, 10_000)).toMatchObject({ ok: true })
      await admin.query(`select set_config('popote.maintenant', '2027-02-01T05:00:00Z', true)`)

      expect(await reserveIci(f, p, 10_000)).toMatchObject({ ok: false, cause: 'balance' })
    })
  })

  it('une personne d’un autre foyer est refusée', async () => {
    const [f, autre] = [await foyer(), await foyer()]
    const p = await personne(autre)
    await expect(admin.query('select * from private.ia_reserve($1, $2, 0)', [f, p]))
      .rejects.toThrow(/n'est pas du foyer/)
  })
})

describe('la fenêtre de 6 h à 6 h, heure de Paris', () => {
  it.each([
    ['2026-11-20T04:59:00Z', '2026-11-19T05:00:00Z', '2026-11-20T05:00:00Z'], // 05:59 à Paris : encore la veille
    ['2026-11-20T05:00:00Z', '2026-11-20T05:00:00Z', '2026-11-21T05:00:00Z'], // 06:00 à Paris : le jour neuf
    ['2027-03-28T03:59:00Z', '2027-03-27T05:00:00Z', '2027-03-28T04:00:00Z'], // passage à l'heure d'été : 23 h
    ['2027-03-28T04:00:00Z', '2027-03-28T04:00:00Z', '2027-03-29T04:00:00Z'],
    ['2027-10-31T04:59:00Z', '2027-10-30T04:00:00Z', '2027-10-31T05:00:00Z'], // retour à l'heure d'hiver : 25 h
    ['2027-10-31T05:00:00Z', '2027-10-31T05:00:00Z', '2027-11-01T05:00:00Z'],
  ])('à %s, le jour court de %s à %s', async (instant, debut, fin) => {
    const { rows } = await admin.query('select * from private.ia_fenetres($1)', [instant])
    expect([rows[0].debut_jour, rows[0].fin_jour]).toEqual([new Date(debut), new Date(fin)])
  })

  it.each([
    ['2026-12-01T04:59:00Z', '2026-11-01T05:00:00Z', '2026-12-01T05:00:00Z'], // le 1er à 05:59 : encore le mois d'avant
    ['2026-12-01T05:00:00Z', '2026-12-01T05:00:00Z', '2027-01-01T05:00:00Z'],
    ['2027-04-01T04:00:00Z', '2027-04-01T04:00:00Z', '2027-05-01T04:00:00Z'],
  ])('à %s, le mois court de %s à %s', async (instant, debut, fin) => {
    const { rows } = await admin.query('select * from private.ia_fenetres($1)', [instant])
    expect([rows[0].debut_mois, rows[0].fin_mois]).toEqual([new Date(debut), new Date(fin)])
  })
})

describe('cinquante appels simultanés', () => {
  it('à un appel du plafond du jour d’un foyer : un seul passe', async () => {
    const f = await foyer()
    const membres = [await personne(f), await personne(f)]
    const { debut_jour } = await fenetres()
    await admin.query(`insert into public.ia_quota (portee, household_id, debut, consomme_microusd)
                       values ('foyer_jour', $1, $2, $3)`, [f, debut_jour, JOUR - 10_000])
    const connexions = await Promise.all(Array.from({ length: 50 }, commeLApi))

    const verdicts = await Promise.all(connexions.map((c, i) => reserve(c, f, membres[i % 2], 10_000)))

    expect(verdicts.filter(v => v.ok)).toHaveLength(1)
    expect(new Set(verdicts.filter(v => !v.ok).map(v => v.cause))).toEqual(new Set(['day']))
    expect(await ligne('foyer_jour', f, null, debut_jour)).toEqual({ consomme: JOUR - 10_000, reserve: 10_000 })
  })

  it('cinquante foyers à un appel du plafond global : un seul passe', async () => {
    const paires = await Promise.all(Array.from({ length: 50 }, async () => {
      const f = await foyer()
      return [f, await personne(f)] as const
    }))
    await laisseAuGlobal(10_000)
    const connexions = await Promise.all(Array.from({ length: 50 }, commeLApi))

    const verdicts = await Promise.all(connexions.map((c, i) => reserve(c, paires[i][0], paires[i][1], 10_000)))

    expect(verdicts.filter(v => v.ok)).toHaveLength(1)
    expect(new Set(verdicts.filter(v => !v.ok).map(v => v.cause))).toEqual(new Set(['global']))
  })

  it('le premier insert du jour d’une personne est contrôlé : le plafond de la personne tient aussi', async () => {
    const f = await foyer()
    const p = await personne(f)
    const connexions = await Promise.all(Array.from({ length: 50 }, commeLApi))

    const verdicts = await Promise.all(connexions.map(c => reserve(c, f, p, PAR_PERSONNE / 10)))

    expect(verdicts.filter(v => v.ok)).toHaveLength(10)
    expect(new Set(verdicts.filter(v => !v.ok).map(v => v.cause))).toEqual(new Set(['person']))
  })
})

describe('l’ordre des verrous', () => {
  it('ia_regle et ia_reserve prennent leurs verrous dans le même ordre : aucun interblocage', async () => {
    const f = await foyer()
    const p = await personne(f)
    const api = await commeLApi()
    const premiere = await reserve(api, f, p, 1_000)
    expect(premiere.ok).toBe(true)
    const { debut_mois } = await fenetres()

    // Une troisième transaction tient la ligne du mois du foyer : la réservation s'arrête dessus après avoir
    // pris la ligne globale, et le règlement, s'il prenait ses verrous à l'envers, prendrait celles du jour
    // et de la personne avant de l'attendre.
    const bloqueur = await commeLApi()
    await bloqueur.query('begin')
    await bloqueur.query(`select 1 from public.ia_quota where portee = 'foyer_mois' and household_id = $1
                           and debut = $2 for update`, [f, debut_mois])
    const reservant = await commeLApi()
    const reglant = await commeLApi()
    const reservation = suivie(reserve(reservant, f, p, 1_000).then(v => v, (e: Error) => e))
    await attends(300)
    const reglement = suivie((async () => {
      await reglant.query('begin')
      await reglant.query('set local role popote_api')
      const { rows } = await reglant.query('select private.ia_regle($1, 500) as fait', [premiere.reservation])
      await reglant.query('commit')
      return rows[0].fait as boolean
    })().then(v => v, async (e: Error) => { await reglant.query('rollback'); return e }))
    await attends(300)
    expect([reservation.fini, reglement.fini]).toEqual([false, false])

    await bloqueur.query('commit')

    const [verdict, regle] = await Promise.all([reservation.p, reglement.p])
    expect(verdict).toMatchObject({ ok: true })
    expect(regle).toBe(true)
  })
})

describe('un départ en cours', () => {
  /* La suppression verrouille le foyer, puis la personne, puis ses lignes d'agrégat (les cascades) : une
     réservation qui prendrait les lignes avant la personne formerait un cycle avec elle. Elle attend donc la
     personne d'abord, et la trouve partie. */
  it.each([
    ['le compte', 'delete from auth.users where id = $1', (_f: string, p: string) => p],
    ['le foyer', 'delete from public.household where id = $1', (f: string) => f],
  ])('la réservation attend que %s soit supprimé, puis le refuse', async (_quoi, suppression, cible) => {
    const f = await foyer()
    const p = await personne(f)
    const supprimant = await commeLApi()
    await supprimant.query('begin')
    await supprimant.query(suppression, [cible(f, p)])

    const reservation = suivie(reserve(await commeLApi(), f, p, 1_000).then(v => v, (e: Error) => e))
    await attends(300)
    expect(reservation.fini).toBe(false)
    await supprimant.query('commit')

    expect(String(await reservation.p)).toMatch(/n'est pas du foyer/)
  })
})

describe('le départ', () => {
  it('efface les agrégats de la personne et la détache de ses réservations, le foyer garde ses comptes', async () => {
    const f = await foyer()
    const [sam, lea] = [await personne(f), await personne(f)]
    const api = await commeLApi()
    const deSam = await reserve(api, f, sam, 2_000)
    await reserve(api, f, lea, 3_000)
    const { debut_jour } = await fenetres()

    await admin.query('select private.efface_ia_quota($1)', [sam])

    expect(await ligne('personne_jour', f, sam, debut_jour)).toBeUndefined()
    expect(await ligne('personne_jour', f, lea, debut_jour)).toEqual({ consomme: 0, reserve: 3_000 })
    expect(await ligne('foyer_jour', f, null, debut_jour)).toEqual({ consomme: 0, reserve: 5_000 })
    const { rows } = await admin.query('select person_id from public.ia_reservation where id = $1', [deSam.reservation])
    expect(rows[0].person_id).toBeNull()

    // La réservation de Sam se règle encore, sur les lignes du foyer.
    await api.query('begin')
    await api.query('set local role popote_api')
    await api.query('select private.ia_regle($1, 1500)', [deSam.reservation])
    await api.query('commit')
    expect(await ligne('foyer_jour', f, null, debut_jour)).toEqual({ consomme: 1_500, reserve: 3_000 })
  })

  it('la suppression du compte emporte aussi ses agrégats et le détache de ses réservations', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const verdict = await reserve(await commeLApi(), f, sam, 2_000)

    await admin.query('delete from auth.users where id = $1', [sam])

    const { rows: agregats } = await admin.query('select 1 from public.ia_quota where person_id = $1', [sam])
    const { rows: reservations } = await admin.query('select person_id from public.ia_reservation where id = $1',
      [verdict.reservation])
    expect(agregats).toHaveLength(0)
    expect(reservations[0].person_id).toBeNull()
  })
})
