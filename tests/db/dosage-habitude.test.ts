/**
 * Le dosage d'une habitude (parcours « Aujourd'hui », A10d) : `public.dosage_d_une_habitude(habitude, jour)` rend
 * ce que le calcul (Python, `domain/dosage.py`) lit, ou le refus qui l'en empêche. Elle ne calcule rien elle-même.
 *
 * Elle lit l'aliment MAINTENANT (des valeurs corrigées comptent) ; une ligne dont l'aliment a été retiré, ou a changé
 * d'unité ou de poids, rend l'habitude obsolète (jamais « 2 g » au lieu de « 2 pots ») ; la journée est celle de la
 * personne seule. Appelée comme le client : rôle `authenticated`, `auth.uid()` posé, horloge de la base réglée au
 * mercredi 10 mars 2027 à 19 h 30, puis la transaction est défaite. Chaque cas a son foyer (Sam et Léa).
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import pg from 'pg'
import { randomUUID } from 'node:crypto'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const db = admin()
let proprietaire: pg.Client

beforeAll(async () => {
  proprietaire = await connexion()
})
afterAll(async () => {
  await proprietaire.end()
})

const SOIR = '2027-03-10T19:30:00+01:00'
const AUJOURDHUI = '2027-03-10'

type Foyer = { sam: Actor; lea: Actor }

async function foyer(nom: string): Promise<Foyer> {
  const sam = await makeActor(`${nom}-sam`)
  const lea = await makeActor(`${nom}-lea`)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
  return { sam, lea }
}

type Dessert = { habitude: string; fromageBlanc: string; granola: string }

async function aliment(membre: Actor, label: string, kcal: number, proteines: number, unite: string, uniteG: number) {
  const { data, error } = await db.from('aliment').insert({
    household_id: membre.householdId, label, kcal_100g: kcal, protein_100g: proteines, unite, unite_g: uniteG,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

/** Une habitude enregistrée par la fonction de 0241, comme le client. */
async function enregistre(membre: Actor, aliments: string[], quantites: number[]) {
  const habitude = randomUUID()
  await commeLeClient(membre, async () => {
    const { rows: [{ r }] } = await proprietaire.query(
      'select public.enregistre_une_habitude($1, $2, $3::uuid[], $4::numeric[]) as r',
      [habitude, `Habitude ${habitude.slice(0, 8)}`, aliments, quantites])
    expect(r.status).toBe('ok')
  }, true)
  return habitude
}

/** Le dessert de Sam : 2 pots de fromage blanc (80 kcal, 8 g) et 40 g de granola. */
async function dessert(membre: Actor): Promise<Dessert> {
  const fromageBlanc = await aliment(membre, 'Fromage blanc', 80, 8, 'pot', 100)
  const granola = await aliment(membre, 'Granola', 400, 10, 'g', 1)
  return { habitude: await enregistre(membre, [fromageBlanc, granola], [2, 40]), fromageBlanc, granola }
}

/** Une transaction comme le client, défaite à la fin sauf `garde` ; `avant` s'y joue en propriétaire. */
async function commeLeClient<T>(appelant: { userId: string }, corps: () => Promise<T>, garde = false, avant?: string) {
  await proprietaire.query('begin')
  try {
    if (avant) await proprietaire.query(avant)
    await proprietaire.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: appelant.userId, role: 'authenticated' }), SOIR])
    await proprietaire.query('set local role authenticated')
    const resultat = await corps()
    await proprietaire.query(garde ? 'commit' : 'rollback')
    return resultat
  } catch (erreur) {
    await proprietaire.query('rollback')
    throw erreur
  }
}

type Dosage = Record<string, unknown> & { status: string }

/** X1 remplacée le temps d'une transaction : son verdict réel (0323) a ses propres tests, `ia-disponibilite`. */
const remplaceLaDisponibilite = (corps: string) => `
  create or replace function private.disponibilite_de_popote(p_household uuid, p_now timestamptz)
  returns table (available boolean, back_at timestamptz)
  language sql stable set search_path = public, pg_temp as $$ ${corps} $$`

/** Le dosage lu comme le client ; Popote disponible, sauf un `avant` qui en dit autrement. */
const dosage = (appelant: { userId: string }, habitude: string, options: { jour?: string | null; avant?: string } = {}) =>
  commeLeClient(appelant, async () => {
    const { rows } = await proprietaire.query('select public.dosage_d_une_habitude($1, $2) as r',
      [habitude, options.jour === undefined ? AUJOURDHUI : options.jour])
    return rows[0].r as Dosage
  }, false, options.avant ?? remplaceLaDisponibilite('select true, null::timestamptz'))

async function objectifs(membre: Actor, kcal: number, proteines: number) {
  expect((await db.from('nutrition_target').insert({
    user_profile_id: membre.userId, household_id: membre.householdId, kcal, protein_g: proteines, fiber_g: 30,
    carb_g: 250, fat_g: 70,
  })).error).toBeNull()
}

/** Un repas noté ce jour-là : `kcal` et `proteines` dans un extra d'une case mangée. */
async function mange(membre: Actor, kcal: number, proteines: number, day = AUJOURDHUI) {
  const { data: slot, error } = await db.from('meal_slot').insert({
    household_id: membre.householdId, user_profile_id: membre.userId, day, meal: 'dejeuner', state: 'mange',
    eaten_at: `${day}T12:30:00+01:00`,
  }).select().single()
  expect(error).toBeNull()
  expect((await db.from('meal_extra').insert({
    household_id: membre.householdId, meal_slot_id: slot!.id, label: 'Déjeuner', grams: 400, kcal,
    protein_g: proteines, fiber_g: 1, carb_g: 1, fat_g: 1, planifie: false,
  })).error).toBeNull()
}

describe('le dosage d’une habitude', () => {
  it('rend les lignes avec les valeurs de l’aliment, et la journée de la personne', async () => {
    const { sam, lea } = await foyer('dosage-dessert')
    const { habitude, fromageBlanc, granola } = await dessert(sam)
    await objectifs(sam, 2000, 100)
    await mange(sam, 1719.6, 60.4)
    await mange(sam, 500, 20, '2027-03-09')
    await mange(lea, 900, 40)

    expect(await dosage(sam, habitude)).toEqual({
      status: 'ok',
      items: [
        { food_id: fromageBlanc, name: 'Fromage blanc', mode: 'unit', unit_label: 'pot', unit_g: 100,
          usual_quantity: 2, kcal_100g: 80, protein_100g: 8 },
        { food_id: granola, name: 'Granola', mode: 'gram', unit_label: 'g', unit_g: 1, usual_quantity: 40,
          kcal_100g: 400, protein_100g: 10 },
      ],
      day: { energy: 1720, protein: 60, energy_exact: 1719.6, protein_exact: 60.4, goals_set: true,
        energy_goal: 2000, protein_goal: 100 },
    })
  })

  it('sans objectifs : la journée le dit', async () => {
    const { lea, sam } = await foyer('dosage-sans-objectifs')
    const { habitude } = await dessert(lea)
    await objectifs(sam, 2000, 100)

    expect((await dosage(lea, habitude)).day).toEqual({ energy: 0, protein: 0, energy_exact: 0, protein_exact: 0,
      goals_set: false, energy_goal: null, protein_goal: null })
  })

  it('lit l’aliment maintenant : des valeurs corrigées ou un nouveau nom comptent, la ligne garde le sien', async () => {
    const { sam } = await foyer('dosage-valeurs')
    const { habitude, fromageBlanc } = await dessert(sam)
    expect((await db.from('aliment').update({ label: 'Fromage blanc 0 %', kcal_100g: 45, protein_100g: 7.5 })
      .eq('id', fromageBlanc)).error).toBeNull()

    const r = await dosage(sam, habitude)

    expect(r.status).toBe('ok')
    expect((r.items as Record<string, unknown>[])[0]).toMatchObject({ name: 'Fromage blanc', kcal_100g: 45,
      protein_100g: 7.5 })
  })

  it('ne laisse aucune trace : ni usage, ni dernière fois', async () => {
    const { sam } = await foyer('dosage-sans-trace')
    const { habitude } = await dessert(sam)

    await dosage(sam, habitude)

    const { rows } = await proprietaire.query('select times_used, last_used_at from public.habit where id = $1',
      [habitude])
    expect(rows).toEqual([{ times_used: 0, last_used_at: null }])
  })
})

describe('les refus', () => {
  it('l’habitude d’un autre, même du foyer, ou inconnue : la même réponse', async () => {
    const { sam, lea } = await foyer('dosage-autre')
    const { habitude } = await dessert(sam)
    const { sam: eve } = await foyer('dosage-autre-foyer')

    for (const [appelant, id] of [[lea, habitude], [eve, habitude], [sam, randomUUID()]] as const) {
      expect(await dosage(appelant, id)).toEqual({ status: 'habitude_introuvable' })
    }
  })

  it('sans foyer : aucun_foyer', async () => {
    const { sam } = await foyer('dosage-orphelin')
    const { habitude } = await dessert(sam)

    expect(await dosage(await makeOrphan(), habitude)).toEqual({ status: 'aucun_foyer' })
  })

  it('un jour absent est refusé', async () => {
    const { sam } = await foyer('dosage-jour')
    const { habitude } = await dessert(sam)

    await expect(dosage(sam, habitude, { jour: null })).rejects.toMatchObject({ code: '22023' })
  })

  it.each([
    ['retiré par l’ancienne appli', `delete from public.aliment where id = $1`],
    ['passé au gramme', `update public.aliment set unite = 'g', unite_g = 1 where id = $1`],
    ['devenu une autre unité', `update public.aliment set unite = 'barquette' where id = $1`],
    ['d’un autre poids', `update public.aliment set unite_g = 125 where id = $1`],
  ])('un aliment %s : habitude_obsolete, jamais un calcul sur une autre unité', async (_cas, changement) => {
    const { sam } = await foyer('dosage-obsolete')
    const { habitude, fromageBlanc } = await dessert(sam)
    await proprietaire.query(changement, [fromageBlanc])

    expect(await dosage(sam, habitude)).toEqual({ status: 'habitude_obsolete' })
  })

  it.each([
    [200, 'ok'],
    [201, 'habitude_obsolete'],
  ])('des valeurs corrigées à %i kcal pour 100 g : 10 000 kcal en tout au plus, la borne de l’enregistrement (%s)',
    async (kcal, statut) => {
      const { sam } = await foyer('dosage-borne')
      const gratin = await aliment(sam, 'Gratin', 100, 5, 'plat', 2500)
      const habitude = await enregistre(sam, [gratin], [2])
      await proprietaire.query('update public.aliment set kcal_100g = $2 where id = $1', [gratin, kcal])

      expect((await dosage(sam, habitude)).status).toBe(statut)
    })

  it('une habitude d’un ancien foyer : ses aliments n’y sont plus, elle est obsolète', async () => {
    // Créé d'abord : le responsable d'un foyer en est le plus ancien membre, Sam y arrive après lui.
    const { sam: hote } = await foyer('dosage-demenage-hote')
    const { sam } = await foyer('dosage-demenage')
    const { habitude } = await dessert(sam)
    expect((await db.from('user_profile').update({ household_id: hote.householdId }).eq('id', sam.userId)).error)
      .toBeNull()

    expect(await dosage(sam, habitude)).toEqual({ status: 'habitude_obsolete' })
  })

  it('Popote au repos : popote_au_repos et son retour ; l’habitude d’un autre reste introuvable', async () => {
    const { sam, lea } = await foyer('dosage-repos')
    const { habitude } = await dessert(sam)
    const avant = remplaceLaDisponibilite(`select false, '2027-03-11T05:00:00Z'::timestamptz`)

    expect(await dosage(sam, habitude, { avant }))
      .toEqual({ status: 'popote_au_repos', back_at: '2027-03-11T05:00:00+00:00' })
    expect(await dosage(lea, habitude, { avant })).toEqual({ status: 'habitude_introuvable' })
  })

  it('Popote au repos l’emporte sur une habitude obsolète : le front n’a rien à proposer', async () => {
    const { sam } = await foyer('dosage-repos-obsolete')
    const { habitude, fromageBlanc } = await dessert(sam)
    await proprietaire.query('delete from public.aliment where id = $1', [fromageBlanc])
    const avant = remplaceLaDisponibilite(`select false, null::timestamptz`)

    expect(await dosage(sam, habitude, { avant })).toEqual({ status: 'popote_au_repos', back_at: null })
  })

  it('une disponibilité en panne : Popote reste disponible, le dosage répond', async () => {
    const { sam } = await foyer('dosage-panne')
    const { habitude } = await dessert(sam)
    const avant = remplaceLaDisponibilite(`select 1 / 0 = 1, null::timestamptz`)

    expect((await dosage(sam, habitude, { avant })).status).toBe('ok')
  })
})
