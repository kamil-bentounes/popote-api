/**
 * Ce que la migration 0334 doit tenir : créer, régler et annuler une session de cuisine (spec § 4.2, § 5, K2).
 * Une création est toujours possible ; seul un menu en cours fait demander « Je le reprends, ou j'en ouvre un
 * autre ? », et deux téléphones qui créent en même temps n'ouvrent qu'un menu. Chaque fonction rend un statut, jamais
 * une exception pour un refus.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Result = { status: string, id?: string, version?: number, state?: string }

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client

async function rpc(actor: Pick<Actor, 'client'>, name: string, args: Record<string, unknown>) {
  const { data, error } = await actor.client.rpc(name, args)
  expect(error).toBeNull()
  return data as Result
}

const create = (actor: Pick<Actor, 'client'>, options: { id?: string, target?: number | null, day?: string | null,
  reuse?: boolean } = {}) => rpc(actor, 'cuisiner_cree_une_session', {
  p_id: options.id ?? crypto.randomUUID(), p_target: options.target === undefined ? 4 : options.target,
  p_day: options.day ?? null, p_reuse: options.reuse ?? true,
})

const settle = (actor: Actor, id: string, version: number, target: number, day: string | null) =>
  rpc(actor, 'cuisiner_regle_la_session', { p_id: id, p_version: version, p_target: target, p_day: day })

const cancel = (actor: Actor, id: string) => rpc(actor, 'cuisiner_annule_la_session', { p_id: id })

async function session(id: string) {
  const { rows } = await owner.query(
    `select state, version, target_servings, day::text, created_on::text, created_by, plan_version, current_plan_id,
            inputs_epoch::int, last_activity_at, ended_at
       from public.cook_session where id = $1`, [id])
  return rows[0]
}

async function today(offset = 0) {
  const { rows } = await owner.query('select (public.aujourdhui() + $1::int)::text as day', [offset])
  return rows[0].day as string
}

/** Fait passer la session par des états permis (la garde de 0330 refuse un saut). */
async function moveTo(id: string, ...states: string[]) {
  for (const state of states) {
    await owner.query('update public.cook_session set state = $2 where id = $1', [id, state])
  }
}

async function created(actor: Actor = cook) {
  const result = await create(actor, { reuse: false })
  expect(result.status).toBe('ok')
  return result.id as string
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-gestion-0334')
  partner = await makeActor('conjoint-gestion-0334')
  neighbour = await makeActor('voisin-gestion-0334')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  owner = await connexion()
})

afterEach(async () => {
  await owner.query('delete from public.cook_session where household_id = any($1)',
    [[cook.householdId, neighbour.householdId]])
})

afterAll(async () => {
  await owner.end()
})

describe('0334 · créer une session', () => {
  it('ouvre une session au menu, en version 1, née aujourd\'hui, au nom de qui la crée', async () => {
    const id = crypto.randomUUID()
    const day = await today(3)

    expect(await create(cook, { id, target: 10, day })).toEqual({ status: 'ok', id, version: 1, state: 'menu' })

    expect(await session(id)).toMatchObject({
      state: 'menu', version: 1, target_servings: 10, day, created_on: await today(), created_by: cook.userId,
    })
  })

  it('rejoue la même création sans en ouvrir une seconde', async () => {
    const id = crypto.randomUUID()
    await create(cook, { id })

    expect(await create(partner, { id, target: 6 })).toEqual({ status: 'replay', id, version: 1, state: 'menu' })

    const { rows } = await owner.query('select count(*)::int as n from public.cook_session where household_id = $1',
      [cook.householdId])
    expect(rows[0].n).toBe(1)
    expect((await session(id)).target_servings).toBe(4)
  })

  it('refuse l\'identifiant d\'une session d\'un autre foyer sans la dévoiler', async () => {
    const id = await created(neighbour)

    expect(await create(cook, { id })).toEqual({ status: 'identifiant_pris' })
  })

  it('demande de reprendre le menu en cours, et en ouvre un autre si on le dit', async () => {
    const first = await created()

    expect(await create(partner)).toEqual({ status: 'session_au_menu_existe', id: first })
    expect((await create(partner, { reuse: false })).status).toBe('ok')
  })

  it('propose le menu le plus récent quand il y en a plusieurs', async () => {
    await created()
    const latest = await created()

    expect(await create(cook)).toEqual({ status: 'session_au_menu_existe', id: latest })
  })

  it('crée librement à côté d\'une session aux courses, prête, en cuisine ou arrêtée (critères 1 et 33)', async () => {
    const shopping = await created()
    await moveTo(shopping, 'shopping')
    const stopped = await created()
    await moveTo(stopped, 'ready', 'cooking', 'stopped')
    const ready = await created()
    await moveTo(ready, 'ready')
    const cooking = await created()
    await moveTo(cooking, 'ready', 'cooking')

    expect((await create(cook)).status).toBe('ok')
  })

  it('ne regarde pas les menus d\'un autre foyer', async () => {
    await created(neighbour)

    expect((await create(cook)).status).toBe('ok')
  })

  it('n\'ouvre qu\'un menu quand deux téléphones créent en même temps', async () => {
    const first = await connexion()
    const second = await connexion()
    try {
      await commeLui(first, cook.userId)
      await commeLui(second, partner.userId)
      const id = crypto.randomUUID()
      const { rows } = await first.query('select public.cuisiner_cree_une_session($1, 4, null, true) as r', [id])
      expect(rows[0].r.status).toBe('ok')

      const late = suivie(second.query(
        'select public.cuisiner_cree_une_session($1, 4, null, true) as r', [crypto.randomUUID()]))
      await attends(300)
      expect(late.fini, 'le second attend le verrou du foyer').toBe(false)
      await first.query('commit')

      expect((await late.p).rows[0].r).toEqual({ status: 'session_au_menu_existe', id })
      await second.query('commit')
    } finally {
      await first.end()
      await second.end()
    }
  })

  it('refuse une cible hors de 1 à 40, un jour passé ou un paramètre absent', async () => {
    for (const options of [{ target: 0 }, { target: 41 }, { target: null }, { day: await today(-1) }]) {
      expect(await create(cook, options), JSON.stringify(options)).toEqual({ status: 'parametre_invalide' })
    }
    expect(await rpc(cook, 'cuisiner_cree_une_session',
      { p_id: null, p_target: 4, p_day: null, p_reuse: true })).toEqual({ status: 'parametre_invalide' })
    expect(await rpc(cook, 'cuisiner_cree_une_session',
      { p_id: crypto.randomUUID(), p_target: 4, p_day: null, p_reuse: null })).toEqual({ status: 'parametre_invalide' })
    expect((await create(cook, { day: await today() })).status).toBe('ok')
  })

  it('rend aucun_foyer à une personne sans foyer', async () => {
    const orphan = await makeOrphan()

    expect(await create(orphan)).toEqual({ status: 'aucun_foyer' })
  })
})

describe('0334 · régler une session', () => {
  it('change la cible et le jour, avance la version et l\'époque, oublie le plan', async () => {
    const id = await created()
    await owner.query(
      `update public.cook_session set plan_version = 'p1', current_plan_id = gen_random_uuid() where id = $1`, [id])
    const before = await session(id)
    const day = await today(2)

    expect(await settle(partner, id, before.version, 12, day))
      .toEqual({ status: 'ok', id, version: before.version + 1, state: 'menu' })

    expect(await session(id)).toMatchObject({
      target_servings: 12, day, version: before.version + 1, plan_version: null, current_plan_id: null,
      inputs_epoch: before.inputs_epoch + 1,
    })
  })

  it('rend la version à jour sur une version périmée, sans rien écrire', async () => {
    const id = await created()

    expect(await settle(cook, id, 7, 6, null)).toEqual({ status: 'version_perimee', version: 1 })
    expect((await session(id)).target_servings).toBe(4)
  })

  it('garde un jour déjà passé que l\'on ne change pas, refuse d\'en poser un nouveau', async () => {
    const id = await created()
    const yesterday = await today(-1)
    await owner.query('update public.cook_session set day = $2 where id = $1', [id, yesterday])
    const { version } = await session(id)

    expect(await settle(cook, id, version, 4, await today(-2))).toEqual({ status: 'parametre_invalide' })
    expect((await settle(cook, id, version, 8, yesterday)).status).toBe('ok')
    expect((await settle(cook, id, version + 1, 8, null)).status).toBe('ok')
  })

  it('refuse une cible hors bornes ou une version absente', async () => {
    const id = await created()

    for (const [version, target] of [[1, 0], [1, 41], [null, 4], [1, null]]) {
      const args = { p_id: id, p_version: version, p_target: target, p_day: null }
      expect(await rpc(cook, 'cuisiner_regle_la_session', args))
        .toEqual({ status: 'parametre_invalide' })
    }
  })

  it('ne règle plus une session en cuisine', async () => {
    const id = await created()
    await moveTo(id, 'ready', 'cooking')
    const { version } = await session(id)

    expect(await settle(cook, id, version, 6, null)).toEqual({ status: 'session_etat_incompatible', state: 'cooking' })
  })

  it('ne trouve pas la session d\'un autre foyer, ni ne la lit', async () => {
    const id = await created(neighbour)

    expect(await settle(cook, id, 1, 6, null)).toEqual({ status: 'session_introuvable' })
    expect(await cancel(cook, id)).toEqual({ status: 'session_introuvable' })
    const { data } = await cook.client.from('cook_session').select('id').eq('id', id)
    expect(data).toEqual([])
  })

  it('note l\'activité au plus une fois toutes les cinq minutes', async () => {
    const id = await created()
    await owner.query(`update public.cook_session set last_activity_at = now() - interval '4 minutes' where id = $1`,
      [id])
    const recent = await session(id)

    await settle(cook, id, recent.version, 5, null)
    expect((await session(id)).last_activity_at).toEqual(recent.last_activity_at)

    await owner.query(`update public.cook_session set last_activity_at = now() - interval '6 minutes' where id = $1`,
      [id])
    const old = await session(id)
    await settle(cook, id, old.version, 6, null)
    expect((await session(id)).last_activity_at.getTime()).toBeGreaterThan(old.last_activity_at.getTime())
  })
})

describe('0334 · annuler une session', () => {
  it('annule une session au menu, aux courses ou prête, et le dit une seule fois', async () => {
    for (const states of [[], ['shopping'], ['ready']]) {
      const id = await created()
      await moveTo(id, ...states)

      expect((await cancel(partner, id)).status).toBe('ok')
      const after = await session(id)
      expect(after.state).toBe('cancelled')
      expect(after.ended_at).not.toBeNull()
      expect(await cancel(cook, id)).toEqual({ status: 'replay', id, version: after.version, state: 'cancelled' })
    }
  })

  it('n\'annule pas une session en cuisine ni une session arrêtée', async () => {
    const id = await created()
    await moveTo(id, 'ready', 'cooking')

    expect(await cancel(cook, id)).toEqual({ status: 'session_etat_incompatible', state: 'cooking' })
    await moveTo(id, 'stopped')
    expect(await cancel(cook, id)).toEqual({ status: 'session_etat_incompatible', state: 'stopped' })
  })

  it('refuse un identifiant absent', async () => {
    expect(await rpc(cook, 'cuisiner_annule_la_session', { p_id: null })).toEqual({ status: 'parametre_invalide' })
  })
})
