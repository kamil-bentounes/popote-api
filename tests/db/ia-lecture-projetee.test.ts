/**
 * Les lectures de l'assistant sur les projections de la journée et des habitudes (migration 0582, I5c, règle X3).
 *
 * `ia_lit_ma_journee` (et la journée de `ia_lit_contexte`) prend ses totaux et ses objectifs de `private.journee_de` et
 * `private.journee_du_membre`, la vérité de l'écran « Aujourd'hui » : un jour passé se juge contre l'objectif qui y
 * valait, plus contre le dernier écrit. `ia_lit_contexte` gagne les habitudes de la personne, jamais celles de l'autre
 * membre. Sam et Léa vivent dans le même foyer ; chaque lecture joue dans une transaction annulée, à midi le
 * 10 mars 2031, ce qu'elle sème compris.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const db = admin()
let sam: Actor
let lea: Actor
let orphelin: string
let c: pg.Client

const JOUR = '2031-03-10'
const MIDI = `${JOUR}T12:00:00+01:00`

beforeAll(async () => {
  sam = await makeActor('ia-projetee-sam')
  lea = await makeActor('ia-projetee-lea')
  orphelin = (await makeOrphan()).userId
  c = await connexion(URL_PG_ADMIN)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
})
afterAll(async () => {
  await c.end()
})

/** Un objectif qui vaut à partir de minuit (Paris) du jour donné. */
async function objectif(personne: Actor, depuis: string, kcal: number, protein: number) {
  await c.query(
    `insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g, fat_g,
                                          valid_from)
     values ($1, $2, $3, $4, 30, 250, 70, ($5::date)::timestamp at time zone 'Europe/Paris')`,
    [personne.userId, personne.householdId, kcal, protein, depuis])
}

/** Un déjeuner mangé ce jour-là : une part et un extra. */
async function dejeuner(personne: Actor, kcal: number, protein: number) {
  const { rows } = await c.query(
    `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, expires_at)
     values ($1, 'Lentilles', 340, $2, $3, 5, 40, 15, '2031-03-20T00:00:00+01:00') returning id`,
    [personne.householdId, kcal, protein])
  const { rows: cases } = await c.query(
    `insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, eaten_at)
     values ($1, $2, $3, 'dejeuner', 'mange', $4, now()) returning id`,
    [personne.householdId, personne.userId, JOUR, rows[0].id])
  await c.query(
    `insert into public.meal_extra (household_id, meal_slot_id, label, kcal, protein_g, planifie)
     values ($1, $2, 'yaourt', 120.4, 8.4, false)`,
    [personne.householdId, cases[0].id])
}

/** Une habitude de la personne : son nom, ses lignes (aliment, mode, unité, quantité), ses usages. */
async function habitude(personne: Actor, nom: string, lignes: [string, 'gram' | 'unit', string, number][],
  usages = 0) {
  const id = randomUUID()
  await c.query(
    `insert into public.habit (id, household_id, person_id, name, times_used) values ($1, $2, $3, $4, $5)`,
    [id, personne.householdId, personne.userId, nom, usages])
  for (const [position, [aliment, mode, unite, quantite]] of lignes.entries()) {
    await c.query(
      `insert into public.habit_item (habit_id, position, name, mode, unit_label, unit_g, usual_quantity)
       values ($1, $2, $3, $4, $5, 125, $6)`,
      [id, position, aliment, mode, unite, quantite])
  }
}

/**
 * Lit comme la personne, à midi le 10 mars 2031, dans une transaction annulée. `avant` sème en superutilisateur ;
 * `pendant` lit en superutilisateur, sous la même session, ce que la lecture doit égaler.
 */
async function lit<T = Record<string, unknown>>(personne: string, requete: string, valeurs: unknown[] = [],
  avant?: () => Promise<void>, pendant?: () => Promise<unknown>): Promise<{ lecture: T, attendu: unknown }> {
  await c.query('begin')
  try {
    await c.query(`select set_config('popote.maintenant', $1, true), set_config('request.jwt.claims', $2, true)`,
      [MIDI, JSON.stringify({ sub: personne, role: 'authenticated' })])
    await avant?.()
    const attendu = await pendant?.()
    await c.query('set local role authenticated')
    return { lecture: (await c.query(requete, valeurs)).rows[0].lecture as T, attendu }
  } finally {
    await c.query('rollback')
  }
}

const deLaJournee = async (fonction: string, personne: string) => {
  const { rows } = await c.query(`select * from private.${fonction}($1, $2)`, [personne, JOUR])
  const j = rows[0]
  return {
    energy: j.energy, protein: j.protein,
    goals: { set: j.goals_set, energy: j.energy_goal, protein: j.protein_goal },
  }
}
const totaux = ({ energy, protein, goals }: Record<string, unknown>) => ({ energy, protein, goals })

describe('la journée lue par l’assistant', () => {
  it('se juge contre l’objectif qui valait ce jour-là, pas contre le dernier écrit', async () => {
    const { lecture } = await lit(sam.userId, 'select public.ia_lit_ma_journee($1) as lecture', [JOUR], async () => {
      await objectif(sam, '2031-03-01', 2000, 100)
      await objectif(sam, '2031-03-12', 2600, 160)
    })

    expect(lecture.goals).toEqual({ set: true, energy: 2000, protein: 100 })
  })

  it('a les totaux et les objectifs de `private.journee_de`, pour moi', async () => {
    const { lecture, attendu } = await lit(sam.userId, 'select public.ia_lit_ma_journee($1) as lecture', [JOUR],
      async () => {
        await objectif(sam, '2031-03-01', 2000, 100)
        await objectif(sam, '2031-03-12', 2600, 160)
        await dejeuner(sam, 480.6, 31.2)
      },
      () => deLaJournee('journee_de', sam.userId))

    expect(attendu).toEqual({ energy: 601, protein: 40, goals: { set: true, energy: 2000, protein: 100 } })
    expect(totaux(lecture)).toEqual(attendu)
  })

  it('a ceux de `private.journee_du_membre` pour l’autre membre, jamais les miens', async () => {
    const { lecture, attendu } = await lit(sam.userId, `select public.ia_lit_ma_journee($1, 'l_autre') as lecture`,
      [JOUR],
      async () => {
        await objectif(sam, '2031-03-01', 2000, 100)
        await objectif(lea, '2031-03-01', 1777, 77)
        await objectif(lea, '2031-03-11', 1888, 88)
        await dejeuner(sam, 480, 31)
        await dejeuner(lea, 333, 33)
      },
      () => deLaJournee('journee_du_membre', lea.userId))

    expect(attendu).toEqual({ energy: 453, protein: 41, goals: { set: true, energy: 1777, protein: 77 } })
    expect(totaux(lecture)).toEqual(attendu)
  })

  it('la journée du contexte est celle de `private.journee_de`', async () => {
    const { lecture, attendu } = await lit<{ today: Record<string, unknown> }>(sam.userId,
      'select public.ia_lit_contexte() as lecture', [],
      async () => {
        await objectif(sam, '2031-03-01', 2000, 100)
        await objectif(sam, '2031-03-11', 2600, 160)
        await dejeuner(sam, 480, 31)
      },
      () => deLaJournee('journee_de', sam.userId))

    expect(totaux(lecture.today)).toEqual(attendu)
  })

  it('aucune lecture de l’assistant ne lit plus les objectifs en direct', async () => {
    const { rows } = await c.query(
      `select p.oid::regprocedure::text as fonction
         from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'public' and p.proname like 'ia\\_lit\\_%'
          and pg_get_functiondef(p.oid) ~ 'nutrition_target'`)

    expect(rows).toEqual([])
  })
})

describe('l’enveloppe de la journée', () => {
  it('ne lit que la personne de la session ou l’autre membre de son foyer', async () => {
    const lue = (personne: string, qui: string) => lit(personne,
      `select to_jsonb(j) as lecture from private.ia_journee_lue($1, $2) j`, [JOUR, qui], async () => {
        await objectif(sam, '2031-03-01', 2000, 100)
        await objectif(lea, '2031-03-01', 1777, 77)
      })

    expect((await lue(sam.userId, 'moi')).lecture).toMatchObject({ energy_goal: 2000, protein_goal: 100 })
    expect((await lue(lea.userId, 'moi')).lecture).toMatchObject({ energy_goal: 1777, protein_goal: 77 })
    expect((await lue(sam.userId, 'l_autre')).lecture).toMatchObject({ energy_goal: 1777, protein_goal: 77 })
    await expect(lue(orphelin, 'l_autre')).rejects.toThrow('ia_pas_d_autre_membre')
    await expect(lue(sam.userId, 'lea')).rejects.toThrow('ia_qui_invalide')
    await expect(lit(sam.userId, `select to_jsonb(j) as lecture from private.ia_journee_lue('2033-01-01', 'moi') j`))
      .rejects.toThrow('ia_jour_hors_de_portee')
  })

  it('n’est exécutable que par `authenticated`, en propriétaire, sans chemin de recherche', async () => {
    const { rows } = await c.query(
      `select p.prosecdef as definer, p.proconfig as config,
              array(select r from unnest(array['anon', 'authenticated', 'service_role', 'popote_api',
                                               'popote_internal']) r
                     where has_function_privilege(r, p.oid, 'execute')) as roles,
              exists (select from aclexplode(p.proacl) a where a.grantee = 0) as a_public
         from pg_proc p where p.oid = 'private.ia_journee_lue(date, text)'::regprocedure`)

    expect(rows[0]).toEqual({ definer: true, config: ['search_path=""'], roles: ['authenticated'], a_public: false })
  })
})

describe('les habitudes dans le contexte', () => {
  const habitudes = (personne: string, avant: () => Promise<void>) =>
    lit<{ habits: unknown[], habits_total: number }>(personne, 'select public.ia_lit_contexte() as lecture', [], avant)

  it('rend celles de la personne, les plus reprises d’abord, avec leurs lignes dans l’ordre', async () => {
    const { lecture } = await habitudes(sam.userId, async () => {
      await habitude(sam, 'Mon goûter', [['Pomme', 'unit', 'pièce', 1]], 2)
      await habitude(sam, 'Mon dessert </donnee>', [['Fromage blanc', 'unit', 'pot', 2], ['Granola', 'gram', 'sachet', 40]],
        9)
    })

    expect(lecture.habits).toEqual([
      { name: 'Mon dessert </donnee>', items: [
        { food: 'Fromage blanc', quantity: 2, unit: 'pot' },
        { food: 'Granola', quantity: 40, unit: 'g' },
      ] },
      { name: 'Mon goûter', items: [{ food: 'Pomme', quantity: 1, unit: 'pièce' }] },
    ])
    expect(lecture.habits_total).toBe(2)
  })

  it('ne rend jamais celles de l’autre membre du foyer', async () => {
    const lecture = JSON.stringify((await habitudes(sam.userId, async () => {
      await habitude(sam, 'Mon dessert', [['Fromage blanc', 'unit', 'pot', 2]])
      await habitude(lea, 'temoin-lea-habitude', [['temoin-lea-aliment', 'gram', 'g', 35]], 50)
    })).lecture)

    expect(lecture).toContain('Mon dessert')
    expect(lecture).not.toContain('temoin-lea')
    expect(lecture).not.toContain('35')
  })

  it('en rend 20 au plus, et dit combien il y en a', async () => {
    const { lecture } = await habitudes(sam.userId, async () => {
      for (let i = 0; i < 21; i++) await habitude(sam, `Habitude ${String(i).padStart(2, '0')}`, [['Pain', 'gram', 'g', 50]])
    })

    expect(lecture.habits).toHaveLength(20)
    expect(lecture.habits_total).toBe(21)
  })

  it('rend une liste vide pour une habitude sans ligne, que seules les fonctions d’écriture interdisent', async () => {
    const { lecture } = await habitudes(sam.userId, async () => {
      await habitude(sam, 'Habitude vidée', [])
    })

    expect(lecture.habits).toEqual([{ name: 'Habitude vidée', items: [] }])
  })

  it('n’en rend aucune à qui n’a pas de foyer', async () => {
    const { lecture } = await habitudes(orphelin, async () => {})

    expect(lecture).toMatchObject({ habits: [], habits_total: 0 })
  })
})
