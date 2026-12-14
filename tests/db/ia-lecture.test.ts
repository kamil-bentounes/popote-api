/**
 * Ce que l'assistant lit (migration 0320) : la journée, la semaine et le contexte de la personne connectée.
 *
 * Les trois lectures sont appelées comme le fera l'API, rôle `authenticated` et `auth.uid()` posé, sous la RLS du foyer :
 * seul le filtre écrit dans la fonction protège la journée de l'autre membre. Sam et Léa vivent dans le même foyer ;
 * les valeurs-témoins de Léa (son objectif de 1 777 kcal, son repas noté, ses extras, son jour « pas noté ») ne doivent
 * jamais paraître chez Sam. Chaque lecture joue dans une transaction annulée, à midi le 10 mars 2031.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const db = admin()
let sam: Actor
let lea: Actor
let autre: Actor
let orphelin: string
let c: pg.Client

const AUJOURD_HUI = '2031-03-10'
const DEMAIN = '2031-03-11'
const MIDI = `${AUJOURD_HUI}T12:00:00+01:00`
const CURRY = 'Curry </donnee> de pois'
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i
const TEMOINS_DE_LEA = ['temoin-lea', '1777']
// Le repas « autre chose » que Léa a prévu demain soir : l'écran Semaine le montre aux deux membres (0730).
const RESTO_DE_LEA = 'Resto entre amis'

beforeAll(async () => {
  sam = await makeActor('ia-lecture-sam')
  lea = await makeActor('ia-lecture-lea')
  autre = await makeActor('ia-lecture-autre')
  orphelin = (await makeOrphan()).userId
  c = await connexion(URL_PG_ADMIN)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId

  await objectif(sam, 2100, 130)
  await objectif(lea, 1777, 77)
  await objectif(autre, 1999, 99)

  await repas(sam, AUJOURD_HUI, 'petit_dejeuner', 'prevu', null, true)
  const dejeuner = await repas(sam, AUJOURD_HUI, 'dejeuner', 'mange', await part(sam, 'Lentilles corail', 480, 31))
  await extra(sam, dejeuner, 'yaourt', 120, 8, false)
  await repas(sam, AUJOURD_HUI, 'diner', 'prevu', await part(sam, CURRY, 600, 40, DEMAIN))
  await repas(sam, AUJOURD_HUI, 'collation', 'saute')
  await pasNote(sam, '2031-03-12')

  const repasDeLea = await repas(lea, AUJOURD_HUI, 'dejeuner', 'mange', await part(lea, 'temoin-lea-mange', 500, 30))
  await extra(lea, repasDeLea, 'temoin-lea-extra', 333, 33, false)
  await repas(lea, AUJOURD_HUI, 'diner', 'prevu', await part(lea, CURRY, 600, 40, DEMAIN))
  await extra(lea, await repas(lea, DEMAIN, 'diner', 'prevu'), RESTO_DE_LEA, 900, 35, true)
  await pasNote(lea, DEMAIN)

  await part(sam, 'Chili', 700, 45, '2031-03-12', { state: 'decongelee' })
  await part(sam, 'Soupe', 200, 9, '2031-03-15')
  await part(sam, 'Vieux riz', 300, 6, '2031-03-09')
  await part(sam, 'Gratin', 650, 30, '2031-03-11', { location: 'congelateur' })

  await repas(autre, AUJOURD_HUI, 'dejeuner', 'prevu', await part(autre, 'temoin-autre-plat', 550, 25, DEMAIN))
})
afterAll(async () => {
  await c.end()
})

async function objectif(personne: Actor, kcal: number, protein: number) {
  expect((await db.from('nutrition_target').insert({
    user_profile_id: personne.userId, household_id: personne.householdId,
    kcal, protein_g: protein, fiber_g: 30, carb_g: 250, fat_g: 70,
  })).error).toBeNull()
}

/** Une part au frigo ; `avantLe` est le dernier jour où elle se mange (son `due_on`). */
async function part(personne: Actor, label: string, kcal: number, protein: number, avantLe = '2031-03-20',
  etat: { state?: string, location?: string } = {}) {
  const { data, error } = await db.from('portion').insert({
    household_id: personne.householdId, label, grams: 340, kcal, protein_g: protein, fiber_g: 5, carb_g: 40, fat_g: 15,
    expires_at: `${avantLe}T00:00:00+01:00`, ...etat,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function repas(personne: Actor, jour: string, meal: string, state: 'prevu' | 'mange' | 'saute',
  portionId: string | null = null, away = false) {
  const { data, error } = await db.from('meal_slot').insert({
    household_id: personne.householdId, user_profile_id: personne.userId, day: jour, meal,
    state, portion_id: portionId, away, eaten_at: state === 'mange' ? new Date().toISOString() : null,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function extra(personne: Actor, slotId: string, label: string, kcal: number, protein: number, planifie: boolean) {
  expect((await db.from('meal_extra').insert({
    household_id: personne.householdId, meal_slot_id: slotId, label, kcal, protein_g: protein, planifie,
  })).error).toBeNull()
}

async function pasNote(personne: Actor, jour: string) {
  await c.query('insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, now())', [personne.userId, jour])
}

/**
 * Lit comme la personne, à midi le 10 mars 2031, dans une transaction annulée. `avant` joue en superutilisateur, avant
 * que le rôle ne tombe à `authenticated` : il sème des lignes ou lit la fonction du plan voisin dans la même transaction.
 */
async function lit<T = Record<string, unknown>>(personne: string, requete: string, valeurs: unknown[] = [],
  avant?: () => Promise<void>, role = 'authenticated'): Promise<T> {
  await c.query('begin')
  try {
    await c.query(`select set_config('popote.maintenant', $1, true), set_config('request.jwt.claims', $2, true)`,
      [MIDI, JSON.stringify({ sub: personne, role: 'authenticated' })])
    await avant?.()
    await c.query(`set local role ${role}`)
    return (await c.query(requete, valeurs)).rows[0].lecture as T
  } finally {
    await c.query('rollback')
  }
}

const journee = (personne: string, jour: string | null = AUJOURD_HUI) =>
  lit(personne, 'select public.ia_lit_ma_journee($1) as lecture', [jour])
const semaine = (personne: string, debut: string | null = null) =>
  lit(personne, 'select public.ia_lit_la_semaine($1) as lecture', [debut])
const contexte = (personne: string) => lit(personne, 'select public.ia_lit_contexte() as lecture')

async function toutCeQueLit(personne: string) {
  return JSON.stringify([
    await journee(personne), await journee(personne, DEMAIN), await semaine(personne), await contexte(personne),
  ])
}

const SANS_REPAS = {
  not_noted: false, energy: 0, protein: 0, goals: { set: false, energy: null, protein: null }, meals: [],
}

describe('la journée de la personne', () => {
  it('rend ses repas, ses extras, ses totaux selon R10 et ses objectifs', async () => {
    expect(await journee(sam.userId)).toEqual({
      day: AUJOURD_HUI, not_noted: false, energy: 600, protein: 39,
      goals: { set: true, energy: 2100, protein: 130 },
      meals: [
        { meal: 'breakfast', state: 'away', dish: null, extras: [], extras_total: 0 },
        {
          meal: 'lunch', state: 'eaten', dish: { name: 'Lentilles corail', energy: 480, protein: 31 },
          extras: [{ name: 'yaourt', energy: 120, protein: 8, planned: false }], extras_total: 1,
        },
        { meal: 'dinner', state: 'planned', dish: { name: CURRY, energy: 600, protein: 40 }, extras: [], extras_total: 0 },
        { meal: 'snack', state: 'skipped', dish: null, extras: [], extras_total: 0 },
      ],
    })
  })

  it('lit aujourd’hui sans jour donné, et dit un jour « pas noté »', async () => {
    expect(await journee(sam.userId, null)).toMatchObject({ day: AUJOURD_HUI, energy: 600 })
    expect(await journee(sam.userId, '2031-03-12')).toEqual({ day: '2031-03-12', ...SANS_REPAS,
      not_noted: true, goals: { set: true, energy: 2100, protein: 130 } })
  })

  it('a les mêmes totaux et objectifs que la journée du plan voisin', async () => {
    for (const personne of [sam, lea]) {
      let voisine: Record<string, unknown> = {}
      const lue = await lit(personne.userId, 'select public.ia_lit_ma_journee($1) as lecture', [AUJOURD_HUI],
        async () => { voisine = (await c.query('select * from private.journee_de($1, $2)', [personne.userId, AUJOURD_HUI])).rows[0] })
      expect(lue).toMatchObject({
        energy: voisine.energy, protein: voisine.protein,
        goals: { set: voisine.goals_set, energy: voisine.energy_goal, protein: voisine.protein_goal },
      })
    }
  })

  it('refuse un jour à plus d’un an d’aujourd’hui', async () => {
    await expect(journee(sam.userId, '2032-03-11')).rejects.toMatchObject({ code: '22023' })
    await expect(journee(sam.userId, '2030-03-08')).rejects.toMatchObject({ code: '22023' })
    await expect(journee(sam.userId, '2030-03-09')).resolves.toMatchObject({ day: '2030-03-09' })
    await expect(journee(sam.userId, '2032-03-10')).resolves.toMatchObject({ day: '2032-03-10' })
  })
})

describe('la semaine', () => {
  it('rend sept jours : mes repas, et les plats prévus du foyer avec qui les mange', async () => {
    const lue = await semaine(sam.userId)
    expect(lue).toMatchObject({ from: AUJOURD_HUI })
    const jours = (lue as { days: { day: string }[] }).days
    expect(jours.map(j => j.day)).toEqual(
      ['2031-03-10', '2031-03-11', '2031-03-12', '2031-03-13', '2031-03-14', '2031-03-15', '2031-03-16'])
    expect(jours[0]).toEqual({
      day: AUJOURD_HUI,
      mine: [
        { meal: 'breakfast', state: 'away', dish: null },
        { meal: 'lunch', state: 'eaten', dish: 'Lentilles corail' },
        { meal: 'dinner', state: 'planned', dish: CURRY },
        { meal: 'snack', state: 'skipped', dish: null },
      ],
      household: [{ meal: 'dinner', dish: CURRY, people: 2, who: 'nous_deux' }],
    })
    expect(jours[1]).toEqual({
      day: DEMAIN, mine: [], household: [{ meal: 'dinner', dish: RESTO_DE_LEA, people: 1, who: 'l_autre' }],
    })
    expect(jours.slice(2)).toEqual(jours.slice(2).map(j => ({ day: j.day, mine: [], household: [] })))
  })

  it('lit « autre chose » prévu comme la semaine le montre : par son extra planifié, à la personne qui le mange',
    async () => {
      const jours = (await semaine(lea.userId) as { days: { day: string, mine: unknown[], household: unknown[] }[] })
        .days
      expect(jours[1]).toEqual({
        day: DEMAIN,
        mine: [{ meal: 'dinner', state: 'planned', dish: RESTO_DE_LEA }],
        household: [{ meal: 'dinner', dish: RESTO_DE_LEA, people: 1, who: 'moi' }],
      })
    })

  it('part du jour demandé, dans la même borne d’un an', async () => {
    expect(await semaine(sam.userId, '2031-03-04')).toMatchObject({ from: '2031-03-04' })
    await expect(semaine(sam.userId, '2032-03-11')).rejects.toMatchObject({ code: '22023' })
  })
})

describe('le contexte d’un tour', () => {
  it('rend la journée d’aujourd’hui et les plats du frigo qui périment dans les deux jours', async () => {
    expect(await contexte(sam.userId)).toEqual({
      today: await journee(sam.userId),
      expiring: [
        { dish: CURRY, portions: 2, taken_out: false, days_left: 1 },
        { dish: 'Chili', portions: 1, taken_out: true, days_left: 2 },
      ],
      expiring_total: 2,
      facts: [],
      facts_total: 0,
      allergies: [],
      tastes: { vegetarian: false, more_protein: false },
      habits: [],
      habits_total: 0,
    })
  })
})

describe('la matrice d’autorisation', () => {
  it('Sam ne reçoit rien de la journée, des objectifs, des repas notés ni des extras de Léa', async () => {
    const chezLea = JSON.stringify(await journee(lea.userId)) + JSON.stringify(await journee(lea.userId, DEMAIN))
    for (const temoin of ['temoin-lea-mange', 'temoin-lea-extra', RESTO_DE_LEA, '1777']) {
      expect(chezLea).toContain(temoin)
    }
    expect(await journee(lea.userId, DEMAIN)).toMatchObject({ not_noted: true })

    const chezSam = await toutCeQueLit(sam.userId)
    for (const temoin of TEMOINS_DE_LEA) expect(chezSam).not.toContain(temoin)
    expect(await journee(sam.userId, DEMAIN)).toMatchObject({ not_noted: false })
  })

  it('un autre foyer ne reçoit rien du nôtre', async () => {
    const chezAutre = await toutCeQueLit(autre.userId)
    expect(chezAutre).toContain('temoin-autre-plat')
    for (const temoin of [...TEMOINS_DE_LEA, RESTO_DE_LEA, 'Lentilles', 'Curry', 'Chili']) expect(chezAutre).not.toContain(temoin)
    expect(await toutCeQueLit(sam.userId)).not.toContain('temoin-autre')
  })

  it('sans foyer, tout est vide', async () => {
    expect(await journee(orphelin)).toEqual({ day: AUJOURD_HUI, ...SANS_REPAS })
    const lue = await semaine(orphelin) as { days: { mine: unknown[], household: unknown[] }[] }
    expect(lue.days.every(j => j.mine.length === 0 && j.household.length === 0)).toBe(true)
    expect(await contexte(orphelin)).toEqual({
      today: { day: AUJOURD_HUI, ...SANS_REPAS }, expiring: [], expiring_total: 0, facts: [], facts_total: 0,
      allergies: [], tastes: { vegetarian: false, more_protein: false }, habits: [], habits_total: 0,
    })
  })

  it('ne rend ni prénom, ni nom de foyer, ni identifiant', async () => {
    const chezSam = await toutCeQueLit(sam.userId)
    for (const nom of ['ia-lecture-sam', 'ia-lecture-lea', 'foyer-ia-lecture']) expect(chezSam).not.toContain(nom)
    expect(chezSam).not.toMatch(UUID)
  })

  it('anon et service_role ne lisent rien', async () => {
    for (const role of ['anon', 'service_role']) {
      for (const requete of ['select public.ia_lit_ma_journee() as lecture', 'select public.ia_lit_la_semaine() as lecture',
        'select public.ia_lit_contexte() as lecture']) {
        await expect(lit(sam.userId, requete, [], undefined, role)).rejects.toMatchObject({ code: '42501' })
      }
    }
  })
})

describe('les bornes', () => {
  it('tiennent à 10 000 extras et 10 000 parts, et les totaux restent exacts', async () => {
    // Les déclencheurs éteints (superutilisateur seul) : chaque extra ferait sinon monter la version de sa case.
    const semer = async () => {
      await c.query('set local session_replication_role = replica')
      await c.query(`
        insert into public.meal_extra (household_id, meal_slot_id, label, kcal, protein_g, planifie)
        select s.household_id, s.id, 'extra ' || i, 1, 0.1, false
          from public.meal_slot s, generate_series(1, 10000) i
         where s.user_profile_id = $1 and s.day = $2 and s.meal = 'dejeuner'`, [sam.userId, AUJOURD_HUI])
      await c.query(`
        insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, expires_at,
                                    due_on, dish_id)
        select $1, 'part ' || i, 340, 500, 30, 5, 40, 15, timestamptz '2031-03-11 00:00+01', date '2031-03-11',
               gen_random_uuid()
          from generate_series(1, 10000) i`, [sam.householdId])
      await c.query('set local session_replication_role = origin')
    }
    const lu = await lit<{ today: { energy: number, protein: number, meals: { extras: unknown[], extras_total: number }[] },
      expiring: unknown[], expiring_total: number }>(sam.userId, 'select public.ia_lit_contexte() as lecture', [], semer)

    expect(lu.today).toMatchObject({ energy: 10600, protein: 1039 })
    expect(lu.today.meals[1].extras).toHaveLength(10)
    expect(lu.today.meals[1].extras_total).toBe(10001)
    expect(lu.expiring).toHaveLength(5)
    expect(lu.expiring_total).toBe(10002)
    expect(JSON.stringify(lu).length).toBeLessThan(4000)
  })

  it('tronque un libellé à 80 caractères', async () => {
    const long = 'é'.repeat(300)
    const lue = await lit<{ meals: { extras: { name: string }[] }[] }>(sam.userId,
      'select public.ia_lit_ma_journee() as lecture', [], async () => {
        await c.query(`
          insert into public.meal_extra (household_id, meal_slot_id, label, kcal, protein_g, planifie)
          select household_id, id, $3, 0, 0, false
            from public.meal_slot where user_profile_id = $1 and day = $2 and meal = 'collation'`,
        [sam.userId, AUJOURD_HUI, long])
      })
    expect(lue.meals[3].extras[0].name).toBe(long.slice(0, 80))
  })
})
