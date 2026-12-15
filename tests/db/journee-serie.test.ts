/**
 * La journée, la série et le moment d'un repas (migration 0231), que l'écran « Aujourd'hui » lira.
 *
 * Les trois fonctions vivent dans `private` : seul leur propriétaire les exécute, comme le fera la fonction qui
 * compose l'écran. Ici, une connexion directe en propriétaire (`postgres`, qui passe outre la RLS) les appelle avec
 * `auth.uid()` posé : c'est le pire cas, celui où seul le filtre écrit dans la fonction protège l'autre membre.
 *
 * Chaque série a ses propres acteurs (un foyer chacun) : une série lit tous les jours de la personne. Ce fichier ne
 * remet jamais la base à zéro.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion, enProprietaire } from './helpers/pg'
import { bilanDuJour } from './front-fige/lib/semaine.ts'

const db = admin()
let sam: Actor
let lea: Actor
let proprietaire: pg.Client

/** Un jour que Léa a mangé dans son ancien foyer, avant de rejoindre celui de Sam. */
const JOUR_DE_L_ANCIEN_FOYER = '2027-01-05'

beforeAll(async () => {
  sam = await makeActor('journee-sam')
  lea = await makeActor('journee-lea')
  proprietaire = await connexion()
  expect((await db.from('nutrition_target').insert({
    user_profile_id: sam.userId, household_id: sam.householdId,
    kcal: 2000, protein_g: 120, fiber_g: 30, carb_g: 250, fat_g: 70,
  })).error).toBeNull()
  const ancien = await repas(lea, JOUR_DE_L_ANCIEN_FOYER, 'dejeuner', 'mange', await part(lea, 500, 30))
  await extra(lea, ancien, 200, 10, false)
  expect((await db.from('nutrition_target').insert({
    user_profile_id: lea.userId, household_id: lea.householdId,
    kcal: 1800, protein_g: 90, fiber_g: 25, carb_g: 220, fat_g: 60,
  })).error).toBeNull()
  // Léa rejoint le foyer de Sam : l'isolement par personne n'a de sens que dans un même foyer.
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
})
afterAll(async () => {
  await proprietaire.end()
})

async function part(personne: Actor, kcal: number, protein: number) {
  const { data, error } = await db.from('portion').insert({
    household_id: personne.householdId, label: 'barquette', grams: 340,
    kcal, protein_g: protein, fiber_g: 5, carb_g: 40, fat_g: 15,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

type Etat = 'prevu' | 'mange' | 'saute'

async function repas(personne: Actor, jour: string, meal: string, state: Etat, portionId: string | null = null) {
  const { data, error } = await db.from('meal_slot').insert({
    household_id: personne.householdId, user_profile_id: personne.userId, day: jour, meal,
    state, portion_id: portionId, eaten_at: state === 'mange' ? new Date().toISOString() : null,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function extra(personne: Actor, slotId: string, kcal: number, protein: number, planifie: boolean) {
  const { error } = await db.from('meal_extra').insert({
    household_id: personne.householdId, meal_slot_id: slotId, label: 'extra', kcal, protein_g: protein, planifie,
  })
  expect(error).toBeNull()
}

/** Appelle une fonction de `private` comme son propriétaire, avec `auth.uid()` = l'appelant (ou personne). */
async function commeAppelant(appelant: Actor | null, requete: string, valeurs: unknown[]) {
  if (appelant) await enProprietaire(proprietaire, appelant.userId)
  else await proprietaire.query('begin')
  try {
    return (await proprietaire.query(requete, valeurs)).rows
  } finally {
    await proprietaire.query('rollback')
  }
}

const journee = (personne: Actor, jour: string, appelant: Actor | null = personne) =>
  commeAppelant(appelant, 'select * from private.journee_de($1, $2)', [personne.userId, jour])

const serie = (personne: Actor, jour: string, appelant: Actor | null = personne) =>
  commeAppelant(appelant, 'select * from private.serie_de($1, $2)', [personne.userId, jour])

/** Ce que l'ancienne appli affiche pour ce jour, lu comme elle le lit (son client, sa requête, sa règle). */
async function bilanDeLAncienneAppli(personne: Actor, jour: string) {
  const { data, error } = await personne.client.from('meal_slot')
    .select('*, portion:portion_id(kcal, protein_g), extras:meal_extra(kcal, protein_g, planifie)')
    .eq('user_profile_id', personne.userId).eq('day', jour)
  expect(error).toBeNull()
  return bilanDuJour(data as never, personne.userId, jour)
}

describe('la journée : la règle R10 de l’ancienne appli, à l’identique', () => {
  it('compte la barquette mangée et l’extra noté : 1 240 kcal et 68 g, sous les objectifs de Sam', async () => {
    const jour = '2027-01-11'
    const dejeuner = await repas(sam, jour, 'dejeuner', 'mange', await part(sam, 480, 31))
    await extra(sam, dejeuner, 760, 37, false)
    await repas(sam, jour, 'diner', 'prevu', await part(sam, 600, 40))
    expect(await journee(sam, jour)).toEqual([{
      energy: 1240, protein: 68, energy_exact: '1240', protein_exact: '68',
      goals_set: true, energy_goal: 2000, protein_goal: 120,
    }])
  })

  it('un extra planifié ne compte que sur une case mangée ; un extra noté compte partout', async () => {
    const jour = '2027-01-12'
    const resto = await repas(sam, jour, 'dejeuner', 'prevu')
    await extra(sam, resto, 900, 35, true)
    await extra(sam, resto, 100, 3, false)
    const sandwich = await repas(sam, jour, 'diner', 'mange')
    await extra(sam, sandwich, 450, 20, true)
    const saute = await repas(sam, jour, 'collation', 'saute', await part(sam, 300, 10))
    await extra(sam, saute, 40, 1, false)
    expect(await journee(sam, jour)).toMatchObject([{ energy: 590, protein: 24 }])
  })

  it('arrondit une seule fois, à la fin, et le demi vers le haut', async () => {
    const tiers = '2027-01-13'
    const slot = await repas(sam, tiers, 'dejeuner', 'prevu')
    for (let i = 0; i < 3; i++) await extra(sam, slot, 0.4, 0.4, false)
    expect(await journee(sam, tiers)).toMatchObject([
      { energy: 1, protein: 1, energy_exact: '1.2', protein_exact: '1.2' }])

    const demi = '2027-01-14'
    await extra(sam, await repas(sam, demi, 'dejeuner', 'prevu'), 2.5, 0.5, false)
    expect(await journee(sam, demi)).toMatchObject([{ energy: 3, protein: 1 }])

    const barquette = '2027-01-16'
    await extra(sam, await repas(sam, barquette, 'dejeuner', 'mange', await part(sam, 0.4, 0.4)), 0.2, 0.2, false)
    expect(await journee(sam, barquette)).toMatchObject([{ energy: 1, protein: 1 }])
  })

  it('une journée vide vaut 0, pas null', async () => {
    expect(await journee(sam, '2027-01-15')).toEqual([{
      energy: 0, protein: 0, energy_exact: '0', protein_exact: '0',
      goals_set: true, energy_goal: 2000, protein_goal: 120,
    }])
  })

  it('sans objectifs dans son foyer, les objectifs valent null : ceux de l’ancien foyer ne suivent pas', async () => {
    expect(await journee(lea, '2027-01-15')).toMatchObject([
      { goals_set: false, energy_goal: null, protein_goal: null }])
  })

  it('lit le dernier objectif posé', async () => {
    const autre = await makeActor('journee-objectif')
    for (const [kcal, protein_g, valid_from] of [[1800, 90, '2026-01-01'], [2200.4, 130.6, '2026-06-01']] as const) {
      expect((await db.from('nutrition_target').insert({
        user_profile_id: autre.userId, household_id: autre.householdId,
        kcal, protein_g, fiber_g: 30, carb_g: 250, fat_g: 70, valid_from,
      })).error).toBeNull()
    }
    expect(await journee(autre, '2027-01-15')).toMatchObject([
      { goals_set: true, energy_goal: 2200, protein_goal: 131 }])
  })

  it('ne compte que le foyer où la personne vit : l’ancien foyer de Léa ne remonte pas', async () => {
    expect(await journee(lea, JOUR_DE_L_ANCIEN_FOYER)).toMatchObject([{ energy: 0, protein: 0 }])
  })

  it('donne les valeurs que l’ancienne appli affiche, cas de `suivi.test.ts` compris', async () => {
    const suivi = '2027-01-18'
    await repas(sam, suivi, 'diner', 'mange', await part(sam, 620, 34))
    await part(sam, 540, 46)

    const melange = '2027-01-19'
    const dejeuner = await repas(sam, melange, 'dejeuner', 'mange', await part(sam, 512.3, 27.45))
    await extra(sam, dejeuner, 88.2, 4.05, false)
    await extra(sam, dejeuner, 130.6, 2.5, true)
    const diner = await repas(sam, melange, 'diner', 'prevu', await part(sam, 610, 41))
    await extra(sam, diner, 210.2, 6.2, false)
    await extra(sam, diner, 900, 30, true)
    await repas(lea, melange, 'dejeuner', 'mange', await part(lea, 700, 50))

    for (const jour of [suivi, melange, '2027-01-11', '2027-01-12', '2027-01-13', '2027-01-14', '2027-01-16']) {
      const ancienne = await bilanDeLAncienneAppli(sam, jour)
      expect(await journee(sam, jour), jour).toMatchObject([{ energy: ancienne.kcal, protein: ancienne.proteinG }])
    }
    expect(await journee(sam, suivi)).toMatchObject([{ energy: 620, protein: 34 }])
    const ancienneDeLea = await bilanDeLAncienneAppli(lea, JOUR_DE_L_ANCIEN_FOYER)
    expect(await journee(lea, JOUR_DE_L_ANCIEN_FOYER)).toMatchObject(
      [{ energy: ancienneDeLea.kcal, protein: ancienneDeLea.proteinG }])
  })
})

describe('la série : les jours d’affilée où la personne a mangé au moins un repas noté', () => {
  const AUJOURDHUI = '2027-02-10'

  /** Une personne neuve qui a, pour chaque écart (en jours avant aujourd'hui), une case dans l'état donné. */
  async function personneAvec(jours: number[], state: Etat = 'mange', meal = 'dejeuner') {
    const personne = await makeActor('serie')
    await poseLesJours(personne, jours, state, meal)
    return personne
  }

  async function poseLesJours(personne: Actor, jours: number[], state: Etat = 'mange', meal = 'dejeuner') {
    await proprietaire.query(
      `insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)
       select $1, $2, $3::date - ecart, $4, $5, case when $5 = 'mange' then now() end
         from unnest($6::int[]) as ecart`,
      [personne.householdId, personne.userId, AUJOURDHUI, meal, state, jours])
  }

  const suite = (n: number, debut = 0) => Array.from({ length: n }, (_, i) => debut + i)

  it('compte sept jours d’affilée, aujourd’hui compris', async () => {
    expect(await serie(await personneAvec(suite(7)), AUJOURDHUI)).toEqual([{ days: 7, counts_today: true }])
  })

  it('compte jusqu’à hier tant qu’aujourd’hui n’a rien', async () => {
    expect(await serie(await personneAvec(suite(7, 1)), AUJOURDHUI)).toEqual([{ days: 7, counts_today: false }])
  })

  it('tombe à 0 après un jour entier sans rien', async () => {
    expect(await serie(await personneAvec(suite(7, 2)), AUJOURDHUI)).toEqual([{ days: 0, counts_today: false }])
  })

  it('repart après un trou d’un jour : le jour d’avant le trou ne compte plus', async () => {
    expect(await serie(await personneAvec([0, 1, 2, 4, 5]), AUJOURDHUI)).toEqual([{ days: 3, counts_today: true }])
  })

  it('compte un repas noté « rien », jamais une case prévue (A-9)', async () => {
    const personne = await personneAvec([0, 2, 3])
    await poseLesJours(personne, [1], 'saute')
    await poseLesJours(personne, [1], 'prevu', 'diner')
    expect(await serie(personne, AUJOURDHUI)).toEqual([{ days: 4, counts_today: true }])

    const rienAujourdhui = await personneAvec([1])
    await poseLesJours(rienAujourdhui, [0], 'saute')
    expect(await serie(rienAujourdhui, AUJOURDHUI)).toEqual([{ days: 2, counts_today: true }])

    const prevue = await personneAvec([1, 2])
    await poseLesJours(prevue, [0], 'prevu')
    expect(await serie(prevue, AUJOURDHUI)).toEqual([{ days: 2, counts_today: false }])
  })

  it('compte une fois un jour de deux repas', async () => {
    const personne = await personneAvec([0, 1])
    await poseLesJours(personne, [0], 'mange', 'diner')
    expect(await serie(personne, AUJOURDHUI)).toEqual([{ days: 2, counts_today: true }])
  })

  it('borne un an d’historique à 366 jours, 365 si aujourd’hui n’a rien', async () => {
    expect(await serie(await personneAvec(suite(400)), AUJOURDHUI)).toEqual([{ days: 366, counts_today: true }])
    expect(await serie(await personneAvec(suite(400, 1)), AUJOURDHUI)).toEqual([{ days: 365, counts_today: false }])
  })

  it('traverse les changements d’heure', async () => {
    const personne = await makeActor('serie-heure')
    for (const jour of ['2027-03-27', '2027-03-28', '2027-03-29', '2027-10-30', '2027-10-31', '2027-11-01']) {
      expect((await db.from('meal_slot').insert({
        household_id: personne.householdId, user_profile_id: personne.userId, day: jour, meal: 'diner',
        state: 'mange', eaten_at: `${jour}T21:30:00+01:00`,
      })).error).toBeNull()
    }
    expect(await serie(personne, '2027-03-29')).toEqual([{ days: 3, counts_today: true }])
    expect(await serie(personne, '2027-11-01')).toEqual([{ days: 3, counts_today: true }])
  })

  it('ne compte que le foyer où la personne vit', async () => {
    expect(await serie(lea, JOUR_DE_L_ANCIEN_FOYER)).toEqual([{ days: 0, counts_today: false }])
  })
})

describe('l’autre membre : rien de lui', () => {
  it('Sam qui demande la journée ou la série de Léa n’obtient aucune ligne', async () => {
    await repas(lea, '2027-01-25', 'dejeuner', 'mange', await part(lea, 400, 20))
    expect(await journee(lea, '2027-01-25')).toMatchObject([{ energy: 400 }])
    expect(await serie(lea, '2027-01-25')).toEqual([{ days: 1, counts_today: true }])

    expect(await journee(lea, '2027-01-25', sam)).toEqual([])
    expect(await serie(lea, '2027-01-25', sam)).toEqual([])
  })

  it('sans personne connectée, aucune ligne', async () => {
    expect(await journee(sam, '2027-01-11', null)).toEqual([])
    expect(await serie(sam, '2027-01-11', null)).toEqual([])
  })
})

describe('le moment d’un repas : midi, 16 h et 19 h, heure de Paris', () => {
  const moment = async (jour: string, meal: string) =>
    (await proprietaire.query(
      `select to_char(private.moment_du_repas($1, $2) at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI') as utc`,
      [jour, meal])).rows[0].utc

  it('suit l’heure d’hiver et l’heure d’été', async () => {
    expect(await moment('2027-03-27', 'dejeuner')).toBe('2027-03-27T11:00')
    expect(await moment('2027-03-28', 'dejeuner')).toBe('2027-03-28T10:00')
    expect(await moment('2027-03-28', 'diner')).toBe('2027-03-28T17:00')
    expect(await moment('2027-10-31', 'diner')).toBe('2027-10-31T18:00')
  })

  it('met le reste de la journée (collation, 0709) à 16 h', async () => {
    expect(await moment('2027-03-28', 'collation')).toBe('2027-03-28T14:00')
  })

  it('n’a pas d’heure pour un repas que l’écran ne connaît pas', async () => {
    expect(await moment('2027-03-28', 'petit_dejeuner')).toBeNull()
  })
})
