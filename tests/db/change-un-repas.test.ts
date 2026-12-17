/**
 * Changer un repas de la semaine (plan Semaine et Frigo, W12 ; spec § 5.2). La liste « Un autre plat » :
 * `public.plats_pour_un_repas` rend les plats qui ont une part libre et bonne pour ce repas, le frigo d'abord, avec la
 * part que le serveur poserait, comme au placement. Puis la feuille : `public.change_un_repas` écrit le choix de chaque
 * convive, tout ou rien, et dit ce qu'il entraîne. Enfin `public.deplace_un_repas` glisse une carte sur un autre repas, pour
 * chacun de ses convives, et l'échange avec ce qui s'y trouvait.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le dimanche 15 novembre 2026 à 17 h 30 (Paris) sauf mention. Le midi est donc passé, le soir ne l'est pas. Les verrous,
 * eux, se prouvent entre deux connexions, sur des lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `change-un-repas-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('change-un-repas-sam')
  voisin = await makeActor('change-un-repas-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

/** Une transaction ouverte comme ce membre, à l'heure du fichier, sur une connexion à elle : pour les verrous. */
async function ouvre(qui: string) {
  const o = await connexion()
  ouvertes.push(o)
  await o.query('begin')
  await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
  await o.query('set local role authenticated')
  return o
}

type R = Record<string, any>
type Appel = { at?: string, qui?: string | null }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {}) {
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await c.query('set local role authenticated')
  const { rows: [{ r }] } = await c.query(sql, valeurs)
  await c.query('reset role')
  return r as T
}

const plats = (day: string, meal: string, personne: string | null = sam.userId, appel: Appel = {}) =>
  comme('select public.plats_pour_un_repas($1, $2, $3) as r', [day, meal, personne], appel)

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, for?: string,
  foyer?: string, recipe?: string }
async function unePart({ label = 'Lasagnes aux légumes', location = 'frigo', state = 'au_frais', due_on, for: pour,
  foyer = sam.householdId, recipe }: Part, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       for_user_id, recipe_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, '2026-11-14', $6, $7)
    returning id, dish_id`, [foyer, label, location, state, due_on, pour ?? null, recipe ?? null])
  return p as { id: string, dish_id: string }
}

async function prevue(portion: string, day: string, meal = 'diner', personne = sam.userId) {
  await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5)`, [sam.householdId, personne, day, meal, portion])
}

const noms = (r: R) => r.choices.map((p: R) => p.dish.short_name)

describe('les plats pour un repas', () => {
  it('rend chaque plat qui a une part libre et bonne, le frigo d’abord, puis le plus pressé, puis par nom', () =>
    dans(async () => {
      const chili = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })
      const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
      const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-18' })
      const dal = await unePart({ label: 'Dal de lentilles', due_on: '2026-11-19' })
      await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })

      const r = await plats('2026-11-17', 'dinner')

      expect(r.status).toBe('ok')
      expect(noms(r)).toEqual(['Curry de pois chiches', 'Dal de lentilles', 'Gratin dauphinois', 'Chili sin carne'])
      expect(r.choices[0]).toEqual({
        dish: { dish_id: curry.dish_id, short_name: 'Curry de pois chiches', image_id: null }, place: 'fridge',
        portions: 1, urgency: { code: 'days_left', days: 3 }, portion_id: curry.id, due_on: '2026-11-18',
        take_out_on: null, still_frozen: false })
      expect(r.choices[1].portion_id).toBe(dal.id)
      expect(r.choices[2]).toMatchObject({ dish: { dish_id: gratin.dish_id }, portions: 2 })
      expect(r.choices[3]).toMatchObject({ dish: { dish_id: chili.dish_id }, place: 'freezer', portions: 1,
        urgency: { code: 'freezer_until', until: '2027-01-30' }, portion_id: chili.id, take_out_on: '2026-11-16',
        still_frozen: false })
    }))

  it('n’offre ni une part réservée, ni une part à jeter, ni une part qui ne sera plus bonne ce jour-là, ni celle d’un autre foyer', () =>
    dans(async () => {
      const prise = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
      await prevue(prise.id, '2026-11-16')
      const attente = await unePart({ label: 'Hachis parmentier', due_on: '2026-11-19' })
      await c.query(`insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
        values ($1, $2, $3, '2026-11-14', 'diner', now())`, [attente.id, sam.householdId, sam.userId])
      await unePart({ label: 'Lasagnes aux légumes', due_on: '2026-11-15' })
      await unePart({ label: 'Lasagnes aux légumes', state: 'mangee', due_on: '2026-11-19' })
      await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-17' })
      await unePart({ label: 'Dal de lentilles', due_on: '2026-11-19', foyer: voisin.householdId })
      const bonne = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-18' })

      const r = await plats('2026-11-17', 'lunch')

      expect(r.choices.map((p: R) => p.portion_id)).toEqual([bonne.id])
      expect(r.choices[0].portions).toBe(1)
    }))

  it('choisit la part comme au placement : la sienne, puis celle de personne, puis celle de l’autre ; sortie, frigo, congélateur', () =>
    dans(async () => {
      const deLea = await unePart({ due_on: '2026-11-18', for: lea })
      const dePersonne = await unePart({ due_on: '2026-11-18' })
      const deSam = await unePart({ due_on: '2026-11-19', for: sam.userId })
      const sortie = await unePart({ label: 'Chili sin carne', state: 'decongelee', due_on: '2026-11-17' })
      await unePart({ label: 'Chili sin carne', due_on: '2026-11-17' })
      await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })

      const pourSam = await plats('2026-11-16', 'dinner')
      const pourLea = await plats('2026-11-16', 'dinner', lea)

      expect(pourSam.choices.find((p: R) => p.dish.short_name === 'Lasagnes aux légumes'))
        .toMatchObject({ portion_id: deSam.id, portions: 3 })
      expect(pourLea.choices.find((p: R) => p.dish.short_name === 'Lasagnes aux légumes').portion_id).toBe(deLea.id)
      await c.query('delete from public.portion where id = $1', [deLea.id])
      expect((await plats('2026-11-16', 'dinner', lea)).choices
        .find((p: R) => p.dish.short_name === 'Lasagnes aux légumes').portion_id).toBe(dePersonne.id)
      expect(pourSam.choices.find((p: R) => p.dish.short_name === 'Chili sin carne'))
        .toMatchObject({ portion_id: sortie.id, place: 'fridge', portions: 3, urgency: { code: 'taken_out_today' } })
    }))

  it('une part congelée se sort la veille ; sur le repas de ce soir, elle reste offerte, encore congelée, après une part du frigo', () =>
    dans(async () => {
      const congelee = await unePart({ location: 'congelateur', due_on: '2027-01-30', for: sam.userId })
      const auFrais = await unePart({ due_on: '2026-11-16', for: lea })
      const chili = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })

      const ceSoir = await plats('2026-11-15', 'dinner')
      const demainMidi = await plats('2026-11-16', 'lunch')

      expect(ceSoir.choices.map((p: R) => [p.portion_id, p.take_out_on, p.still_frozen])).toEqual([
        [auFrais.id, null, false], [chili.id, null, true]])
      expect(demainMidi.choices.find((p: R) => p.dish.short_name === 'Lasagnes aux légumes'))
        .toMatchObject({ portion_id: congelee.id, place: 'freezer', take_out_on: '2026-11-15', still_frozen: false })
    }))

  it('le frigo d’abord : la part du frigo de l’autre, qui ne tiendra pas, passe avant sa propre part congelée', () =>
    dans(async () => {
      const deSam = await unePart({ label: 'Crumble aux pommes', due_on: '2026-11-21', for: sam.userId })
      await unePart({ label: 'Crumble aux pommes', location: 'congelateur', due_on: '2027-03-17', for: lea })

      expect((await plats('2026-11-18', 'lunch', lea)).choices).toEqual([expect.objectContaining({
        portion_id: deSam.id, place: 'fridge', portions: 2, due_on: '2026-11-21', take_out_on: null })])
    }))

  it('montre la photo de la recette de la part choisie', () => dans(async () => {
    // La photo vient d'ordinaire de la page de la recette ; ici, posée telle quelle, sans son déclencheur.
    await c.query('set local session_replication_role = replica')
    const { rows: [{ id: recette }] } = await c.query(`insert into public.recipe (title, freezable, image_url)
      values ('Lasagnes', true, 'https://exemple.test/lasagnes.jpg') returning id`)
    await c.query('set local session_replication_role = origin')
    await unePart({ due_on: '2026-11-18', recipe: recette })

    expect((await plats('2026-11-16', 'dinner')).choices[0].dish.image_id).toBe(recette)
  }))

  it('vaut pour un membre du foyer, et pour soi sans personne donnée', () => dans(async () => {
    const part = await unePart({ due_on: '2026-11-18', for: lea })

    expect((await plats('2026-11-16', 'dinner', null, { qui: lea })).choices[0].portion_id).toBe(part.id)
    expect((await plats('2026-11-16', 'dinner', lea)).choices[0].portion_id).toBe(part.id)
    expect((await plats('2026-11-16', 'dinner', null)).choices).toHaveLength(1)
  }))

  it('rend une liste vide quand rien ne se pose', () => dans(async () => {
    expect(await plats('2026-11-16', 'dinner')).toEqual({ status: 'ok', choices: [] })
  }))

  it.each([
    ['un repas passé', '2026-11-15', 'lunch'],
    ['un jour passé', '2026-11-14', 'dinner'],
    ['au-delà de la semaine', '2026-11-22', 'lunch'],
    ['un repas qui n’est ni le midi ni le soir', '2026-11-16', 'diner'],
  ])('refuse %s : cible_impossible', (_cas, day, meal) => dans(async () => {
    await unePart({ due_on: '2026-11-19' })

    expect(await plats(day, meal)).toEqual({ status: 'cible_impossible' })
  }))

  it('ouvre le dernier jour de la semaine et le soir jusqu’à minuit', () => dans(async () => {
    await unePart({ location: 'congelateur', due_on: '2027-01-30' })

    expect((await plats('2026-11-21', 'dinner')).choices).toHaveLength(1)
    expect((await plats('2026-11-15', 'dinner', sam.userId, { at: '2026-11-15T23:59:00+01:00' })).status).toBe('ok')
  }))

  it('rend introuvable une personne d’un autre foyer ou inconnue, sans rien dire de ses plats', () => dans(async () => {
    await unePart({ due_on: '2026-11-19', foyer: voisin.householdId })

    expect(await plats('2026-11-16', 'dinner', voisin.userId)).toEqual({ status: 'introuvable' })
    expect(await plats('2026-11-16', 'dinner', randomUUID())).toEqual({ status: 'introuvable' })
  }))

  it('rend aucun_foyer sans foyer ou sans personne connectée', () => dans(async () => {
    expect(await plats('2026-11-16', 'dinner', null, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await plats('2026-11-16', 'dinner', null, { qui: null })).toEqual({ status: 'aucun_foyer' })
  }))

  it('est fermée à anon et la fonction privée à tout rôle applicatif', async () => {
    const { rows } = await c.query(`select r.rolname,
        has_function_privilege(r.rolname, 'public.plats_pour_un_repas(date, text, uuid)', 'execute') as publique,
        has_function_privilege(r.rolname,
          'private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz)', 'execute') as privee
      from pg_roles r where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
      order by r.rolname`)
    expect(rows).toEqual([
      { rolname: 'anon', publique: false, privee: false },
      { rolname: 'authenticated', publique: true, privee: false },
      { rolname: 'popote_api', publique: false, privee: false },
      { rolname: 'popote_internal', publique: false, privee: false },
      { rolname: 'service_role', publique: false, privee: false },
    ])
  })
})

type Plan = { kind: 'portion', dish_id: string, portion_id?: string } | { kind: 'other', label: string }
  | { kind: 'away' } | { kind: 'empty' }
type Convive = { person_id?: string, slot_version?: number, plan: Plan }

const pourSam = (convive: Convive) => ({ person_id: sam.userId, slot_version: 0, ...convive })

const change = (day: string, meal: string, convives: Convive[] | unknown, { op = randomUUID(), ...appel }:
  Appel & { op?: string } = {}) =>
  comme('select public.change_un_repas($1, $2, $3, $4) as r',
    [op, day, meal, JSON.stringify(Array.isArray(convives) ? convives.map(pourSam) : convives)], appel)

const plat = (part: { dish_id: string }, portion_id?: string): Plan =>
  ({ kind: 'portion', dish_id: part.dish_id, ...(portion_id ? { portion_id } : {}) })

async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', away = false,
  personne = sam.userId, foyer = sam.householdId }: { day: string, meal?: string, state?: string, away?: boolean,
  personne?: string, foyer?: string }, client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-15T12:00Z' end, $6, $7)
    returning id, version`, [foyer, personne, day, meal, state, portion, away])
  return s as { id: string, version: number }
}

async function unExtra(slot: string, label: string, planifie: boolean) {
  await c.query(`insert into public.meal_extra (household_id, meal_slot_id, label, planifie) values ($1, $2, $3, $4)`,
    [sam.householdId, slot, label, planifie])
}

const cases = async (foyer = sam.householdId, client: pg.Client = c) => (await client.query(
  `select user_profile_id as personne, to_char(day, 'YYYY-MM-DD') as day, meal, state, portion_id, set_by, away, version
     from public.meal_slot where household_id = $1 order by day, meal, user_profile_id`, [foyer])).rows

const extras = async () => (await c.query(
  `select s.user_profile_id as personne, e.label, e.planifie
     from public.meal_extra e join public.meal_slot s on s.id = e.meal_slot_id
    where e.household_id = $1 order by e.label`, [sam.householdId])).rows

const operations = async () => (await c.query(
  'select id, person_id, kind from public.week_operation where household_id = $1 order by created_at, id',
  [sam.householdId])).rows

const dueOn = async (portion: string) => (await c.query(
  `select to_char(due_on, 'YYYY-MM-DD') as d from public.portion where id = $1`, [portion])).rows[0].d

const repasDe = (semaine: R, day: string, personne = sam.userId, meal = 'dinner') =>
  semaine.days.find((d: R) => d.day === day).meals.find((m: R) => m.meal === meal).slots
    .find((s: R) => s.person_id === personne)

describe('changer un repas', () => {
  it('« Un autre plat » sur un repas vide : la part choisie comme au placement, la case créée, la semaine rendue', () =>
    dans(async () => {
      const deLea = await unePart({ due_on: '2026-11-19', for: lea })
      await unePart({ due_on: '2026-11-18' })
      const deSam = await unePart({ due_on: '2026-11-19', for: sam.userId })

      const r = await change('2026-11-17', 'dinner', [{ plan: plat(deSam) }])

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', meals: [{ day: '2026-11-17', meal: 'dinner' }],
        consequences: [] })
      expect(repasDe(r.week, '2026-11-17')).toMatchObject({ state: 'planned', version: 1 })
      expect(await cases()).toEqual([{ personne: sam.userId, day: '2026-11-17', meal: 'diner', state: 'prevu',
        portion_id: deSam.id, set_by: sam.userId, away: false, version: 1 }])
      expect((await change('2026-11-18', 'dinner', [{ person_id: lea, plan: plat(deSam) }])).status).toBe('ok')
      expect((await cases()).find(k => k.personne === lea).portion_id).toBe(deLea.id)
    }))

  it('choisit comme au placement : sortie, frigo, puis congélateur ; une part congelée sur ce soir en dernier recours', () =>
    dans(async () => {
      const congelee = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })
      const auFrais = await unePart({ label: 'Chili sin carne', due_on: '2026-11-19' })
      const sortie = await unePart({ label: 'Chili sin carne', state: 'decongelee', due_on: '2026-11-17' })

      await change('2026-11-16', 'dinner', [{ plan: plat(congelee) }])
      await change('2026-11-15', 'dinner', [{ plan: plat(congelee) }])
      await change('2026-11-15', 'dinner', [{ person_id: lea, plan: plat(congelee) }])

      expect((await cases()).map(k => [k.day, k.personne, k.portion_id])).toEqual(expect.arrayContaining([
        ['2026-11-16', sam.userId, sortie.id], ['2026-11-15', sam.userId, auFrais.id],
        ['2026-11-15', lea, congelee.id]]))
    }))

  it('le frigo d’abord : seule, Léa prend la part du frigo de Sam avant sa part congelée, sans rien à sortir', () =>
    dans(async () => {
      const deSam = await unePart({ label: 'Crumble aux pommes', due_on: '2026-11-21', for: sam.userId })
      const congelee = await unePart({ label: 'Crumble aux pommes', location: 'congelateur', due_on: '2027-03-17',
        for: lea })

      expect(await change('2026-11-18', 'lunch', [{ person_id: lea, plan: plat(congelee) }]))
        .toMatchObject({ status: 'ok', consequences: [] })
      expect((await cases()).map(k => [k.personne, k.portion_id])).toEqual([[lea, deSam.id]])
    }))

  it('à deux, la part du frigo destinée à l’un reste à l’un, même quand l’autre est servi d’abord', () =>
    dans(async () => {
      // Les convives se servent dans l'ordre de leurs identifiants : les deux sens sont joués, un repas chacun.
      const auFraisPourLea = await unePart({ label: 'Crumble aux pommes', due_on: '2026-11-21', for: lea })
      const congeleePourSam = await unePart({ label: 'Crumble aux pommes', location: 'congelateur',
        due_on: '2027-03-17', for: sam.userId })
      const auFraisPourSam = await unePart({ label: 'Lentilles aux lardons', due_on: '2026-11-21', for: sam.userId })
      const congeleePourLea = await unePart({ label: 'Lentilles aux lardons', location: 'congelateur',
        due_on: '2027-03-17', for: lea })

      for (const [jour, part] of [['2026-11-18', auFraisPourLea], ['2026-11-19', auFraisPourSam]] as const) {
        expect((await change(jour, 'dinner', [{ plan: plat(part) }, { person_id: lea, plan: plat(part) }])).status)
          .toBe('ok')
      }

      expect((await cases()).map(k => [k.day, k.personne, k.portion_id])).toEqual(expect.arrayContaining([
        ['2026-11-18', lea, auFraisPourLea.id], ['2026-11-18', sam.userId, congeleePourSam.id],
        ['2026-11-19', sam.userId, auFraisPourSam.id], ['2026-11-19', lea, congeleePourLea.id]]))
    }))

  it('choisir un autre plat remplace : l’ancienne part redevient libre, sa date inchangée', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-19' })
    const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-19' })
    const k = await uneCase(lasagnes.id, { day: '2026-11-17' })

    const r = await change('2026-11-17', 'dinner', [{ slot_version: k.version, plan: plat(curry) }])

    expect(r).toMatchObject({ status: 'ok', consequences: [
      { code: 'part_released', person_id: sam.userId, dish_id: lasagnes.dish_id }] })
    expect((await cases())[0]).toMatchObject({ portion_id: curry.id, version: k.version + 1 })
    expect(await dueOn(lasagnes.id)).toBe('2026-11-19')
    expect((await plats('2026-11-18', 'dinner')).choices.map((p: R) => p.portion_id)).toEqual([lasagnes.id])
  }))

  it('le même plat garde sa part, sans rien entraîner', () => dans(async () => {
    const dePersonne = await unePart({ due_on: '2026-11-19' })
    await unePart({ due_on: '2026-11-19', for: sam.userId })
    const k = await uneCase(dePersonne.id, { day: '2026-11-17' })

    const r = await change('2026-11-17', 'dinner', [{ slot_version: k.version, plan: plat(dePersonne) }])

    expect(r).toMatchObject({ status: 'ok', consequences: [] })
    expect((await cases())[0].portion_id).toBe(dePersonne.id)
  }))

  it('critère 4 : Sam passe mardi soir à « Sam » seul, la part de Léa redevient libre', () => dans(async () => {
    const pourSamPart = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
    const pourLea = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
    await uneCase(pourSamPart.id, { day: '2026-11-17' })
    const k = await uneCase(pourLea.id, { day: '2026-11-17', personne: lea })

    const r = await change('2026-11-17', 'dinner', [{ person_id: lea, slot_version: k.version, plan: { kind: 'empty' } }])

    expect(r).toMatchObject({ status: 'ok', consequences: [
      { code: 'part_released', person_id: lea, dish_id: pourLea.dish_id }] })
    expect(repasDe(r.week, '2026-11-17', lea)).toMatchObject({ state: 'nothing_planned' })
    expect((await cases()).map(x => [x.personne, x.portion_id, x.away])).toEqual(expect.arrayContaining([
      [sam.userId, pourSamPart.id, false], [lea, null, false]]))
    expect((await plats('2026-11-17', 'dinner', lea)).choices[0].portion_id).toBe(pourLea.id)
  }))

  it('« Pour qui ? » : ajouter Léa lui donne une part libre du même plat ; sans part, plus_de_part et rien d’écrit', () =>
    dans(async () => {
      const prise = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
      await uneCase(prise.id, { day: '2026-11-17' })
      const op = randomUUID()

      const refus = await change('2026-11-17', 'dinner', [{ person_id: lea, plan: plat(prise) }], { op })

      expect(refus).toMatchObject({ status: 'plus_de_part', person_ids: [lea], dish_id: prise.dish_id })
      expect(repasDe(refus.week, '2026-11-17', lea)).toMatchObject({ state: 'nothing_planned' })
      expect(await cases()).toHaveLength(1)
      expect(await operations()).toEqual([])

      const libre = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
      expect(await change('2026-11-17', 'dinner', [{ person_id: lea, plan: plat(prise) }], { op }))
        .toMatchObject({ status: 'ok', outcome: 'done' })
      expect((await cases()).find(x => x.personne === lea).portion_id).toBe(libre.id)
    }))

  it('tout ou rien : si une personne n’a plus de part, aucune case ne change', () => dans(async () => {
    const seule = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })

    const r = await change('2026-11-17', 'dinner', [{ plan: plat(seule) }, { person_id: lea, plan: plat(seule) }])

    expect(r).toMatchObject({ status: 'plus_de_part', dish_id: seule.dish_id })
    expect(r.person_ids).toHaveLength(1)
    expect(await cases()).toEqual([])
  }))

  it('une part donnée se pose telle quelle ; réservée ailleurs ou d’un autre plat : plus_de_part', () =>
    dans(async () => {
      const deLea = await unePart({ due_on: '2026-11-19', for: lea })
      await unePart({ due_on: '2026-11-19', for: sam.userId })
      const ailleurs = await unePart({ due_on: '2026-11-19' })
      await uneCase(ailleurs.id, { day: '2026-11-18', personne: lea })
      const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-19' })

      expect((await change('2026-11-17', 'dinner', [{ plan: plat(deLea, deLea.id) }])).status).toBe('ok')
      expect((await cases()).find(x => x.day === '2026-11-17').portion_id).toBe(deLea.id)
      expect(await change('2026-11-16', 'dinner', [{ plan: plat(ailleurs, ailleurs.id) }]))
        .toMatchObject({ status: 'plus_de_part', person_ids: [sam.userId], dish_id: ailleurs.dish_id })
      expect(await change('2026-11-16', 'dinner', [{ plan: plat(deLea, curry.id) }]))
        .toMatchObject({ status: 'plus_de_part', dish_id: deLea.dish_id })
      expect(await change('2026-11-16', 'dinner', [{ plan: plat(deLea, randomUUID()) }]))
        .toMatchObject({ status: 'plus_de_part' })
    }))

  it('la part d’un autre foyer ne se pose jamais, ni par son plat ni par son identifiant : plus_de_part', () =>
    dans(async () => {
      const chezLeVoisin = await unePart({ label: 'Dal de lentilles', due_on: '2026-11-19', foyer: voisin.householdId })

      expect(await change('2026-11-16', 'dinner', [{ plan: plat(chezLeVoisin) }]))
        .toMatchObject({ status: 'plus_de_part', person_ids: [sam.userId], dish_id: chezLeVoisin.dish_id })
      expect(await change('2026-11-16', 'dinner', [{ plan: plat(chezLeVoisin, chezLeVoisin.id) }]))
        .toMatchObject({ status: 'plus_de_part', person_ids: [sam.userId] })
      expect(await cases()).toEqual([])
    }))

  it('une part ne se pose pas après sa date (trop_tard) ; une part à jeter ne se pose jamais', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-17' })
    const aJeter = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-15' })

    expect(await change('2026-11-17', 'dinner', [{ plan: plat(lasagnes) }]))
      .toEqual({ status: 'trop_tard', dish_id: lasagnes.dish_id, due_on: '2026-11-17' })
    expect(await change('2026-11-17', 'lunch', [{ plan: plat(lasagnes, lasagnes.id) }]))
      .toEqual({ status: 'trop_tard', dish_id: lasagnes.dish_id, due_on: '2026-11-17' })
    expect((await change('2026-11-16', 'dinner', [{ plan: plat(aJeter) }])).status).toBe('plus_de_part')
    expect((await change('2026-11-16', 'dinner', [{ plan: plat(aJeter, aJeter.id) }])).status).toBe('plus_de_part')
    expect(await cases()).toEqual([])
    expect((await change('2026-11-16', 'dinner', [{ plan: plat(lasagnes) }])).status).toBe('ok')
  }))

  it('« Autre chose » : un extra planifié au libellé net, la part libérée ; ce qui est mangé « en plus » reste', () =>
    dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-19' })
      const k = await uneCase(lasagnes.id, { day: '2026-11-17' })
      await unExtra(k.id, 'Ancien resto', true)
      await unExtra(k.id, 'Yaourt', false)
      const version = (await cases())[0].version

      const r = await change('2026-11-17', 'dinner', [{ slot_version: version, plan: { kind: 'other', label: '  Resto ' } }])

      expect(r).toMatchObject({ status: 'ok', consequences: [
        { code: 'part_released', person_id: sam.userId, dish_id: lasagnes.dish_id }] })
      expect(repasDe(r.week, '2026-11-17')).toMatchObject({ state: 'planned', plan: { kind: 'other', label: 'Resto' } })
      expect((await cases())[0]).toMatchObject({ state: 'prevu', portion_id: null, away: false })
      expect(await extras()).toEqual([{ personne: sam.userId, label: 'Resto', planifie: true },
        { personne: sam.userId, label: 'Yaourt', planifie: false }])
    }))

  it.each([
    ['vide', ''], ['blanc', '   '], ['trop long', 'x'.repeat(81)], ['avec un caractère de contrôle', 'Re\u0007sto'],
  ])('refuse un libellé %s : donnees_invalides', (_cas, label) => dans(async () => {
    expect(await change('2026-11-17', 'dinner', [{ plan: { kind: 'other', label } }]))
      .toEqual({ status: 'donnees_invalides' })
  }))

  it('« Je ne mange pas là » : la part reste au frigo, ou au congélateur', () => dans(async () => {
    const frigo = await unePart({ due_on: '2026-11-19' })
    const congel = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })
    const ks = await uneCase(frigo.id, { day: '2026-11-17' })
    const kl = await uneCase(congel.id, { day: '2026-11-17', personne: lea })

    const r = await change('2026-11-17', 'dinner', [{ slot_version: ks.version, plan: { kind: 'away' } },
      { person_id: lea, slot_version: kl.version, plan: { kind: 'away' } }])

    expect(r.status).toBe('ok')
    expect(r.consequences).toHaveLength(2)
    expect(r.consequences).toEqual(expect.arrayContaining([
      { code: 'part_stays_in_fridge', person_id: sam.userId, dish_id: frigo.dish_id },
      { code: 'part_stays_in_freezer', person_id: lea, dish_id: congel.dish_id }]))
    expect((await cases()).map(x => [x.portion_id, x.away])).toEqual([[null, true], [null, true]])
    expect(repasDe(r.week, '2026-11-17', lea)).toMatchObject({ state: 'away' })
  }))

  it('« Vider » : un repas « pas là » ou « autre chose » redevient « rien de prévu », sa case gardée ; pas un repas vide', () =>
    dans(async () => {
      const absent = await uneCase(null, { day: '2026-11-17', away: true })
      const resto = await uneCase(null, { day: '2026-11-18' })
      await unExtra(resto.id, 'Resto', true)
      const versionResto = (await cases()).find(x => x.day === '2026-11-18').version

      expect(await change('2026-11-17', 'dinner', [{ slot_version: absent.version, plan: { kind: 'empty' } }]))
        .toMatchObject({ status: 'ok', consequences: [] })
      expect(await change('2026-11-18', 'dinner', [{ slot_version: versionResto, plan: { kind: 'empty' } }]))
        .toMatchObject({ status: 'ok' })
      expect((await cases()).map(x => [x.day, x.state, x.away])).toEqual([
        ['2026-11-17', 'prevu', false], ['2026-11-18', 'prevu', false]])
      expect(await extras()).toEqual([])
      expect(await change('2026-11-19', 'dinner', [{ plan: { kind: 'empty' } }]))
        .toEqual({ status: 'cible_impossible' })
    }))

  it('une part congelée posée plus tard se sort la veille ; sur ce soir, elle est permise sans rien à sortir', () =>
    dans(async () => {
      const chili = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })
      await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })

      expect(await change('2026-11-17', 'lunch', [{ plan: plat(chili) }])).toMatchObject({ status: 'ok',
        meals: [{ day: '2026-11-17', meal: 'lunch' }],
        consequences: [{ code: 'take_out_needed', dish_id: chili.dish_id, day: '2026-11-17', meal: 'lunch',
          take_out_on: '2026-11-16' }] })
      expect(await change('2026-11-15', 'dinner', [{ plan: plat(chili) }]))
        .toMatchObject({ status: 'ok', consequences: [] })
    }))

  it('un repas noté ne se change pas : repas_note, avec qui l’a noté, rien d’écrit', () => dans(async () => {
    const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
    await uneCase(null, { day: '2026-11-15', state: 'mange', personne: lea })
    const saute = await uneCase(null, { day: '2026-11-16', state: 'saute' })

    const r = await change('2026-11-15', 'dinner', [{ plan: plat(gratin) },
      { person_id: lea, slot_version: 1, plan: plat(gratin) }])

    expect(r).toMatchObject({ status: 'repas_note', person_ids: [lea] })
    expect(repasDe(r.week, '2026-11-15', lea)).toMatchObject({ state: 'eaten_other' })
    expect(await change('2026-11-16', 'dinner', [{ slot_version: saute.version, plan: { kind: 'away' } }]))
      .toMatchObject({ status: 'repas_note', person_ids: [sam.userId] })
    expect((await cases()).map(x => x.state)).toEqual(['mange', 'saute'])
  }))

  it.each([
    ['le midi passé', '2026-11-15', 'lunch', 'repas_passe'],
    ['un jour passé', '2026-11-14', 'dinner', 'repas_passe'],
    ['au-delà de la semaine', '2026-11-22', 'lunch', 'cible_impossible'],
    ['un repas qui n’est ni le midi ni le soir', '2026-11-16', 'diner', 'cible_impossible'],
  ])('refuse %s : %s', (_cas, day, meal, status) => dans(async () => {
    expect(await change(day, meal, [{ plan: { kind: 'away' } }])).toEqual({ status })
    expect(await operations()).toEqual([])
  }))

  it('le repas de ce soir se change jusqu’à minuit, le dernier jour de la semaine aussi', () => dans(async () => {
    expect((await change('2026-11-15', 'dinner', [{ plan: { kind: 'away' } }],
      { at: '2026-11-15T23:59:00+01:00' })).status).toBe('ok')
    expect((await change('2026-11-21', 'dinner', [{ plan: { kind: 'away' } }])).status).toBe('ok')
  }))

  it('critère 18 : le repas a changé depuis la lecture (case, « Resto » de l’ancienne appli, case née) : semaine_changee', () =>
    dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-19' })
      const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-19' })
      const changee = await uneCase(lasagnes.id, { day: '2026-11-17' })
      await c.query('update public.meal_slot set away = false, portion_id = null where id = $1', [changee.id])
      const resto = await uneCase(null, { day: '2026-11-18' })
      await unExtra(resto.id, 'Resto', true)
      await uneCase(null, { day: '2026-11-19', away: true })
      const avant = await cases()

      for (const [day, version] of [['2026-11-17', changee.version], ['2026-11-18', resto.version],
        ['2026-11-19', 0]] as const) {
        const r = await change(day, 'dinner', [{ slot_version: version, plan: plat(curry) }])
        expect(r.status, day).toBe('semaine_changee')
        expect(r.week.today, day).toBe('2026-11-15')
      }
      expect(await cases()).toEqual(avant)
      expect(await operations()).toEqual([])
    }))

  it('le rejeu : le même identifiant ne réécrit rien ; pour un autre contenu ou une autre personne, il est pris', () =>
    dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-19' })
      await unePart({ due_on: '2026-11-19' })
      const op = randomUUID()
      const envoi = [{ plan: plat(lasagnes) }]

      expect((await change('2026-11-17', 'dinner', envoi, { op })).outcome).toBe('done')
      const apres = await cases()
      const deNouveau = await change('2026-11-17', 'dinner', envoi, { op })

      expect(deNouveau).toMatchObject({ status: 'ok', outcome: 'already_done',
        meals: [{ day: '2026-11-17', meal: 'dinner' }], consequences: [] })
      expect(deNouveau.week.today).toBe('2026-11-15')
      expect(await cases()).toEqual(apres)
      expect(await operations()).toEqual([{ id: op, person_id: sam.userId, kind: 'meal_change' }])
      expect(await change('2026-11-18', 'dinner', envoi, { op })).toEqual({ status: 'identifiant_deja_utilise' })
      expect(await change('2026-11-17', 'dinner', envoi, { op, qui: lea }))
        .toEqual({ status: 'identifiant_deja_utilise' })
    }))

  it.each([
    ['pas un tableau', { plan: { kind: 'away' } }],
    ['un tableau vide', []],
    ['deux fois la même personne', [{ person_id: 'S', slot_version: 0, plan: { kind: 'away' } },
      { person_id: 'S', slot_version: 0, plan: { kind: 'empty' } }]],
    ['sans personne', [{ slot_version: 0, plan: { kind: 'away' } }]],
    ['une personne illisible', [{ person_id: 'Sam', slot_version: 0, plan: { kind: 'away' } }]],
    ['sans version', [{ person_id: 'S', plan: { kind: 'away' } }]],
    ['une version négative', [{ person_id: 'S', slot_version: -1, plan: { kind: 'away' } }]],
    ['sans plan', [{ person_id: 'S', slot_version: 0 }]],
    ['un plan inconnu', [{ person_id: 'S', slot_version: 0, plan: { kind: 'resto' } }]],
    ['un plat sans plat', [{ person_id: 'S', slot_version: 0, plan: { kind: 'portion' } }]],
    ['autre chose sans libellé', [{ person_id: 'S', slot_version: 0, plan: { kind: 'other' } }]],
    ['deux fois la même part', [{ person_id: 'S', slot_version: 0, plan: { kind: 'portion', dish_id: 'D', portion_id: 'P' } },
      { person_id: 'L', slot_version: 0, plan: { kind: 'portion', dish_id: 'D', portion_id: 'P' } }]],
  ])('refuse un envoi %s : donnees_invalides, sans garder l’identifiant', (_cas, envoi) => dans(async () => {
    const [d, p] = [randomUUID(), randomUUID()]
    const convives = JSON.parse(JSON.stringify(envoi).replaceAll('"S"', `"${sam.userId}"`)
      .replaceAll('"L"', `"${lea}"`).replaceAll('"D"', `"${d}"`).replaceAll('"P"', `"${p}"`))

    expect(await comme('select public.change_un_repas($1, $2, $3, $4) as r',
      [randomUUID(), '2026-11-17', 'dinner', JSON.stringify(convives)])).toEqual({ status: 'donnees_invalides' })
    expect(await operations()).toEqual([])
  }))

  it('rend introuvable une personne d’un autre foyer ou inconnue', () => dans(async () => {
    expect(await change('2026-11-17', 'dinner', [{ person_id: voisin.userId, plan: { kind: 'away' } }]))
      .toEqual({ status: 'introuvable' })
    expect(await change('2026-11-17', 'dinner', [{ plan: { kind: 'away' } },
      { person_id: randomUUID(), plan: { kind: 'away' } }])).toEqual({ status: 'introuvable' })
    expect(await cases()).toEqual([])
  }))

  it('rend aucun_foyer sans foyer ou sans personne connectée', () => dans(async () => {
    expect(await change('2026-11-17', 'dinner', [{ plan: { kind: 'away' } }], { qui: orphelin }))
      .toEqual({ status: 'aucun_foyer' })
    expect(await change('2026-11-17', 'dinner', [{ plan: { kind: 'away' } }], { qui: null }))
      .toEqual({ status: 'aucun_foyer' })
  }))

  it('est ouverte au seul rôle authenticated', async () => {
    const { rows } = await c.query(`select r.rolname,
        has_function_privilege(r.rolname, 'public.change_un_repas(uuid, date, text, jsonb)', 'execute') as ouverte
      from pg_roles r where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
      order by r.rolname`)
    expect(rows).toEqual([
      { rolname: 'anon', ouverte: false },
      { rolname: 'authenticated', ouverte: true },
      { rolname: 'popote_api', ouverte: false },
      { rolname: 'popote_internal', ouverte: false },
      { rolname: 'service_role', ouverte: false },
    ])
  })
})

describe('changer un repas, les verrous : jamais 40P01', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('change-un-repas-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  const changeDans = (o: pg.Client, day: string, convives: { person_id: string, plan: Plan }[]) => o.query(
    'select public.change_un_repas($1, $2, \'dinner\', $3) as r',
    [randomUUID(), day, JSON.stringify(convives.map(x => ({ slot_version: 0, ...x })))])

  it('deux changements du même repas, les convives en ordres contraires : le second attend, puis voit la semaine changée',
    async () => {
      const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19', foyer: s.householdId }, proprio)
      await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19', foyer: s.householdId }, proprio)
      // Le repas du dernier convive (dans l'ordre des identifiants) tenu, comme par un « Mangé » en cours. Le premier
      // l'envoie en tête : trié, il prend d'abord l'autre repas, puis attend ; sans tri, il attendrait les mains vides
      // pendant que le second prendrait l'autre repas, et les deux se bloqueraient l'un l'autre.
      const [avant, apres] = [s.userId, l].sort()
      const tenant = await ouvre(s.userId)
      await tenant.query(`select pg_advisory_xact_lock(hashtext('repas'), hashtext($1 || '2026-11-17diner'))`, [apres])
      const premier = await ouvre(s.userId)
      const p1 = suivie(changeDans(premier, '2026-11-17', [{ person_id: apres, plan: plat(gratin) },
        { person_id: avant, plan: plat(gratin) }]))
      await attends(300)
      const second = await ouvre(l)
      const p2 = suivie(changeDans(second, '2026-11-17', [{ person_id: avant, plan: { kind: 'away' } },
        { person_id: apres, plan: { kind: 'away' } }]))
      await attends(300)
      expect([p1.fini, p2.fini]).toEqual([false, false])

      await tenant.query('commit')
      expect((await p1.p).rows[0].r).toMatchObject({ status: 'ok' })
      await attends(300)
      expect(p2.fini, 'le second n’a pas attendu le premier').toBe(false)
      await premier.query('commit')
      expect((await p2.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
      await second.query('rollback')
      expect((await cases(s.householdId, proprio)).map(k => k.away)).toEqual([false, false])
    })

  it('attend un « Mangé » du même repas (la clé de note_un_repas), puis refuse : la semaine a changé', async () => {
    const mange = await ouvre(s.userId)
    expect((await mange.query(`select public.note_un_repas($1, '2026-11-15', 'diner', '2026-11-15', 'diner', null, $2) as r`,
      [randomUUID(), JSON.stringify([{ type: 'free', label: 'Soupe', kcal: 300, protein_g: 10, grams: null,
        estimated: true }])])).rows[0].r).toMatchObject({ status: 'ok' })
    const changement = await ouvre(s.userId)
    const r = suivie(changeDans(changement, '2026-11-15', [{ person_id: s.userId, plan: { kind: 'away' } }]))
    await attends(300)
    expect(r.fini, 'le changement n’a pas attendu le repas').toBe(false)
    await mange.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
    await changement.query('rollback')
  })

  it('une part prise par un autre repas pendant l’écriture : le changement attend, puis plus_de_part', async () => {
    const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-19', foyer: s.householdId }, proprio)
    const autre = await ouvre(l)
    expect((await changeDans(autre, '2026-11-18', [{ person_id: l, plan: plat(curry) }])).rows[0].r)
      .toMatchObject({ status: 'ok' })
    const changement = await ouvre(s.userId)
    const r = suivie(changeDans(changement, '2026-11-19', [{ person_id: s.userId, plan: plat(curry) }]))
    await attends(300)
    expect(r.fini, 'le changement n’a pas attendu la part').toBe(false)
    await autre.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'plus_de_part', person_ids: [s.userId] })
    await changement.query('rollback')
  })
})

type Bout = { day: string, meal: string, persons: { person_id: string, slot_version: number }[] }
/** Un bout du déplacement : un repas, et pour chaque personne de la carte la version de sa case lue. */
const bout = (day: string, meal: string, ...convives: [string, number][]): Bout =>
  ({ day, meal, persons: convives.map(([person_id, slot_version]) => ({ person_id, slot_version })) })

const deplace = (from: Bout | unknown, to: Bout | unknown, { op = randomUUID(), ...appel }: Appel & { op?: string } = {}) =>
  comme('select public.deplace_un_repas($1, $2, $3) as r', [op, JSON.stringify(from), JSON.stringify(to)], appel)

const cartesDe = (semaine: R, day: string, meal = 'dinner') =>
  semaine.days.find((d: R) => d.day === day).meals.find((m: R) => m.meal === meal).cards

describe('déplacer un repas', () => {
  it('critère 5 : le curry congelé de mercredi soir, glissé sur mardi midi, s’y pose et se sort lundi', () =>
    dans(async () => {
      const curry = await unePart({ label: 'Curry de pois chiches', location: 'congelateur', due_on: '2027-01-30' })
      const mercredi = await uneCase(curry.id, { day: '2026-11-18' })

      const r = await deplace(bout('2026-11-18', 'dinner', [sam.userId, mercredi.version]),
        bout('2026-11-17', 'lunch', [sam.userId, 0]))

      expect(r).toMatchObject({ status: 'ok', outcome: 'done',
        meals: [{ day: '2026-11-18', meal: 'dinner' }, { day: '2026-11-17', meal: 'lunch' }],
        consequences: [{ code: 'take_out_needed', dish_id: curry.dish_id, day: '2026-11-17', meal: 'lunch',
          take_out_on: '2026-11-16' }] })
      expect(cartesDe(r.week, '2026-11-17', 'lunch')).toEqual([expect.objectContaining({ kind: 'portion',
        dish_id: curry.dish_id, person_ids: [sam.userId], label: { code: 'to_take_out', day: '2026-11-16' } })])
      expect(repasDe(r.week, '2026-11-18')).toMatchObject({ state: 'nothing_planned', version: 2 })
      expect(await cases()).toEqual([
        { personne: sam.userId, day: '2026-11-17', meal: 'dejeuner', state: 'prevu', portion_id: curry.id,
          set_by: sam.userId, away: false, version: 1 },
        { personne: sam.userId, day: '2026-11-18', meal: 'diner', state: 'prevu', portion_id: null,
          set_by: sam.userId, away: false, version: 2 },
      ])
      expect(await operations()).toEqual([expect.objectContaining({ person_id: sam.userId, kind: 'meal_move' })])
    }))

  it('critère 5 : une part ne se pose pas après sa date (trop_tard, sa date) ; la veille, si', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-19' })
    const mardi = await uneCase(lasagnes.id, { day: '2026-11-17' })
    const avant = await cases()

    expect(await deplace(bout('2026-11-17', 'dinner', [sam.userId, mardi.version]),
      bout('2026-11-19', 'lunch', [sam.userId, 0])))
      .toEqual({ status: 'trop_tard', dish_id: lasagnes.dish_id, due_on: '2026-11-19' })
    expect(await cases()).toEqual(avant)
    expect(await operations()).toEqual([])
    expect((await deplace(bout('2026-11-17', 'dinner', [sam.userId, mardi.version]),
      bout('2026-11-18', 'dinner', [sam.userId, 0]))).status).toBe('ok')
  }))

  it('sur un repas occupé, les deux s’échangent ; la part qui revient ne se pose pas non plus après sa date', () =>
    dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-21' })
      const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-25' })
      const courte = await unePart({ label: 'Dal de lentilles', due_on: '2026-11-18' })
      const mardi = await uneCase(lasagnes.id, { day: '2026-11-17' })
      const jeudi = await uneCase(gratin.id, { day: '2026-11-19' })
      const lundi = await uneCase(courte.id, { day: '2026-11-16' })

      const r = await deplace(bout('2026-11-17', 'dinner', [sam.userId, mardi.version]),
        bout('2026-11-19', 'dinner', [sam.userId, jeudi.version]))

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', consequences: [] })
      expect((await cases()).map(k => [k.day, k.portion_id, k.version])).toEqual([
        ['2026-11-16', courte.id, lundi.version], ['2026-11-17', gratin.id, 2], ['2026-11-19', lasagnes.id, 2]])
      const avant = await cases()
      expect(await deplace(bout('2026-11-19', 'dinner', [sam.userId, 2]),
        bout('2026-11-16', 'dinner', [sam.userId, lundi.version])))
        .toEqual({ status: 'trop_tard', dish_id: courte.dish_id, due_on: '2026-11-18' })
      expect(await cases()).toEqual(avant)
    }))

  it('une carte à deux se déplace pour les deux ; le « Resto » de Léa, à l’arrivée, part à sa place', () =>
    dans(async () => {
      const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-21' })
      const deLea = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-21' })
      const deSam = await uneCase(curry.id, { day: '2026-11-18' })
      const aLea = await uneCase(deLea.id, { day: '2026-11-18', personne: lea })
      const resto = await uneCase(null, { day: '2026-11-19', meal: 'dejeuner', personne: lea })
      await unExtra(resto.id, 'Resto', true)

      const r = await deplace(bout('2026-11-18', 'dinner', [lea, aLea.version], [sam.userId, deSam.version]),
        bout('2026-11-19', 'lunch', [sam.userId, 0], [lea, resto.version + 1]))

      expect(r).toMatchObject({ status: 'ok', meals: [{ day: '2026-11-18', meal: 'dinner' }, { day: '2026-11-19',
        meal: 'lunch' }], consequences: [] })
      expect(cartesDe(r.week, '2026-11-19', 'lunch')).toEqual([expect.objectContaining({ kind: 'portion',
        dish_id: curry.dish_id, person_ids: expect.arrayContaining([sam.userId, lea]) })])
      expect(cartesDe(r.week, '2026-11-18')).toEqual([expect.objectContaining({ kind: 'other', text: 'Resto',
        person_ids: [lea] })])
      expect((await cases()).map(k => [k.personne, k.day, k.meal, k.portion_id])).toEqual(expect.arrayContaining([
        [sam.userId, '2026-11-18', 'diner', null], [lea, '2026-11-18', 'diner', null],
        [sam.userId, '2026-11-19', 'dejeuner', curry.id], [lea, '2026-11-19', 'dejeuner', deLea.id]]))
      expect(await extras()).toEqual([{ personne: lea, label: 'Resto', planifie: true }])
      expect(repasDe(r.week, '2026-11-18', lea)).toMatchObject({ state: 'planned' })
    }))

  it('« Autre chose » part avec son libellé ; ce qui a été mangé « en plus » reste à son repas', () => dans(async () => {
    const ceSoir = await uneCase(null, { day: '2026-11-15' })
    await unExtra(ceSoir.id, 'Pizza', true)
    await unExtra(ceSoir.id, 'Chips', false)

    const r = await deplace(bout('2026-11-15', 'dinner', [sam.userId, ceSoir.version + 2]),
      bout('2026-11-16', 'dinner', [sam.userId, 0]))

    expect(r.status).toBe('ok')
    expect(repasDe(r.week, '2026-11-15')).toMatchObject({ state: 'nothing_planned' })
    expect(cartesDe(r.week, '2026-11-16')).toEqual([expect.objectContaining({ kind: 'other', text: 'Pizza' })])
    expect((await c.query(`select to_char(s.day, 'YYYY-MM-DD') as day, e.label, e.planifie
        from public.meal_extra e join public.meal_slot s on s.id = e.meal_slot_id
       where e.household_id = $1 order by e.label`, [sam.householdId])).rows).toEqual([
      { day: '2026-11-15', label: 'Chips', planifie: false }, { day: '2026-11-16', label: 'Pizza', planifie: true }])
  }))

  it('une part congelée posée sur ce soir est permise, encore congelée ; le même jour, rien de plus à sortir', () =>
    dans(async () => {
      const chili = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })
      const midi = await uneCase(chili.id, { day: '2026-11-17', meal: 'dejeuner' })

      expect(await deplace(bout('2026-11-17', 'lunch', [sam.userId, midi.version]),
        bout('2026-11-17', 'dinner', [sam.userId, 0]))).toMatchObject({ status: 'ok', consequences: [] })
      const r = await deplace(bout('2026-11-17', 'dinner', [sam.userId, 1]), bout('2026-11-15', 'dinner', [sam.userId, 0]))

      expect(r).toMatchObject({ status: 'ok', consequences: [] })
      expect(cartesDe(r.week, '2026-11-15')).toEqual([expect.objectContaining({ dish_id: chili.dish_id,
        label: { code: 'still_frozen' } })])
    }))

  it('si l’un des repas visés est noté ou « pas là », rien ne bouge : repas_note, avec qui', () => dans(async () => {
    const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-21' })
    const deLea = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-21' })
    const deSam = await uneCase(curry.id, { day: '2026-11-18' })
    const aLea = await uneCase(deLea.id, { day: '2026-11-18', personne: lea })
    const pasLa = await uneCase(null, { day: '2026-11-19', personne: lea, away: true })
    const saute = await uneCase(null, { day: '2026-11-20', personne: lea, state: 'saute' })
    const mange = await uneCase(null, { day: '2026-11-15', state: 'mange' })
    const avant = await cases()
    const carte = bout('2026-11-18', 'dinner', [sam.userId, deSam.version], [lea, aLea.version])

    const r = await deplace(carte, bout('2026-11-19', 'dinner', [sam.userId, 0], [lea, pasLa.version]))

    expect(r).toMatchObject({ status: 'repas_note', person_ids: [lea] })
    expect(repasDe(r.week, '2026-11-19', lea)).toMatchObject({ state: 'away' })
    expect(await deplace(carte, bout('2026-11-20', 'dinner', [sam.userId, 0], [lea, saute.version])))
      .toMatchObject({ status: 'repas_note', person_ids: [lea] })
    expect(await deplace(bout('2026-11-15', 'dinner', [sam.userId, mange.version]),
      bout('2026-11-16', 'dinner', [sam.userId, 0]))).toMatchObject({ status: 'repas_note', person_ids: [sam.userId] })
    expect(await cases()).toEqual(avant)
    expect(await operations()).toEqual([])
  }))

  it.each([
    ['le même repas', '2026-11-17', 'dinner', 'cible_impossible'],
    ['un repas qui n’est ni le midi ni le soir', '2026-11-16', 'diner', 'cible_impossible'],
    ['au-delà de la semaine', '2026-11-22', 'lunch', 'cible_impossible'],
    ['le midi passé', '2026-11-15', 'lunch', 'repas_passe'],
    ['un jour passé', '2026-11-14', 'dinner', 'repas_passe'],
  ])('refuse de poser sur %s (%s %s) : %s, rien d’écrit', (_cas, day, meal, status) => dans(async () => {
    const mardi = await uneCase((await unePart({ due_on: '2026-11-21' })).id, { day: '2026-11-17' })
    const avant = await cases()

    expect(await deplace(bout('2026-11-17', 'dinner', [sam.userId, mardi.version]), bout(day, meal, [sam.userId, 0])))
      .toEqual({ status })
    expect(await cases()).toEqual(avant)
    expect(await operations()).toEqual([])
  }))

  it('refuse de déplacer un repas passé (repas_passe) ou vide (cible_impossible)', () => dans(async () => {
    const midi = await uneCase((await unePart({ due_on: '2026-11-21' })).id, { day: '2026-11-15', meal: 'dejeuner' })
    const vide = await uneCase(null, { day: '2026-11-17' })

    expect(await deplace(bout('2026-11-15', 'lunch', [sam.userId, midi.version]),
      bout('2026-11-16', 'dinner', [sam.userId, 0]))).toEqual({ status: 'repas_passe' })
    expect(await deplace(bout('2026-11-17', 'dinner', [sam.userId, vide.version]),
      bout('2026-11-16', 'dinner', [sam.userId, 0]))).toEqual({ status: 'cible_impossible' })
    expect(await deplace(bout('2026-11-18', 'dinner', [sam.userId, 0]), bout('2026-11-16', 'dinner', [sam.userId, 0])))
      .toEqual({ status: 'cible_impossible' })
    expect(await operations()).toEqual([])
  }))

  it('le repas de ce soir se déplace jusqu’à minuit, jusqu’au dernier jour de la semaine', () => dans(async () => {
    const ceSoir = await uneCase((await unePart({ due_on: '2026-11-25' })).id, { day: '2026-11-15' })

    expect((await deplace(bout('2026-11-15', 'dinner', [sam.userId, ceSoir.version]),
      bout('2026-11-21', 'dinner', [sam.userId, 0]), { at: '2026-11-15T23:59:00+01:00' })).status).toBe('ok')
  }))

  it('critère 18 : un des deux repas a changé depuis la lecture (case, « Resto » de l’ancienne appli, case née) : semaine_changee',
    () => dans(async () => {
      const mardi = await uneCase((await unePart({ due_on: '2026-11-21' })).id, { day: '2026-11-17' })
      const resto = await uneCase(null, { day: '2026-11-18' })
      await unExtra(resto.id, 'Resto', true)
      await uneCase(null, { day: '2026-11-19' })
      const avant = await cases()

      for (const [from, to] of [
        [bout('2026-11-17', 'dinner', [sam.userId, mardi.version - 1]), bout('2026-11-20', 'dinner', [sam.userId, 0])],
        [bout('2026-11-17', 'dinner', [sam.userId, mardi.version]), bout('2026-11-18', 'dinner', [sam.userId, resto.version])],
        [bout('2026-11-17', 'dinner', [sam.userId, mardi.version]), bout('2026-11-19', 'dinner', [sam.userId, 0])],
      ]) {
        const r = await deplace(from, to)
        expect(r.status, to.day).toBe('semaine_changee')
        expect(r.week.today, to.day).toBe('2026-11-15')
      }
      expect(await cases()).toEqual(avant)
      expect(await operations()).toEqual([])
    }))

  it('le rejeu : le même identifiant ne réécrit rien ; pour un autre contenu, une autre personne ou un changement, il est pris',
    () => dans(async () => {
      const mardi = await uneCase((await unePart({ due_on: '2026-11-21' })).id, { day: '2026-11-17' })
      const op = randomUUID()
      const envoi = [bout('2026-11-17', 'dinner', [sam.userId, mardi.version]), bout('2026-11-18', 'dinner', [sam.userId, 0])]

      expect((await deplace(...envoi, { op })).outcome).toBe('done')
      const apres = await cases()
      const deNouveau = await deplace(...envoi, { op })

      expect(deNouveau).toMatchObject({ status: 'ok', outcome: 'already_done',
        meals: [{ day: '2026-11-17', meal: 'dinner' }, { day: '2026-11-18', meal: 'dinner' }], consequences: [] })
      expect(deNouveau.week.today).toBe('2026-11-15')
      expect(await cases()).toEqual(apres)
      expect(await operations()).toEqual([{ id: op, person_id: sam.userId, kind: 'meal_move' }])
      expect(await deplace(envoi[0], bout('2026-11-19', 'dinner', [sam.userId, 0]), { op }))
        .toEqual({ status: 'identifiant_deja_utilise' })
      expect(await deplace(...envoi, { op, qui: lea })).toEqual({ status: 'identifiant_deja_utilise' })
      const changement = randomUUID()
      expect((await change('2026-11-19', 'dinner', [{ plan: { kind: 'away' } }], { op: changement })).status).toBe('ok')
      expect(await deplace(...envoi, { op: changement })).toEqual({ status: 'identifiant_deja_utilise' })
    }))

  const mardi = (persons: unknown) => ({ day: '2026-11-17', meal: 'dinner', persons })
  const mercredi = (persons: unknown) => ({ day: '2026-11-18', meal: 'dinner', persons })
  it.each([
    ['un départ qui n’est pas un objet', [], mercredi([{ person_id: 'S', slot_version: 0 }])],
    ['des personnes qui ne sont pas un tableau', mardi({ person_id: 'S', slot_version: 1 }),
      mercredi({ person_id: 'S', slot_version: 0 })],
    ['sans personne', mardi([]), mercredi([])],
    ['des personnes différentes', mardi([{ person_id: 'S', slot_version: 1 }]), mercredi([{ person_id: 'L', slot_version: 0 }])],
    ['une personne d’un seul côté', mardi([{ person_id: 'S', slot_version: 1 }, { person_id: 'L', slot_version: 0 }]),
      mercredi([{ person_id: 'S', slot_version: 0 }])],
    ['deux fois la même personne', mardi([{ person_id: 'S', slot_version: 1 }, { person_id: 'S', slot_version: 1 }]),
      mercredi([{ person_id: 'S', slot_version: 0 }, { person_id: 'S', slot_version: 0 }])],
    ['une personne sans identifiant', mardi([{ slot_version: 1 }]), mercredi([{ slot_version: 0 }])],
    ['une personne illisible', mardi([{ person_id: 'Sam', slot_version: 1 }]), mercredi([{ person_id: 'Sam', slot_version: 0 }])],
    ['sans version', mardi([{ person_id: 'S' }]), mercredi([{ person_id: 'S', slot_version: 0 }])],
    ['une version négative', mardi([{ person_id: 'S', slot_version: 1 }]), mercredi([{ person_id: 'S', slot_version: -1 }])],
    ['sans jour', { meal: 'dinner', persons: [{ person_id: 'S', slot_version: 1 }] },
      mercredi([{ person_id: 'S', slot_version: 0 }])],
    ['un jour illisible', mardi([{ person_id: 'S', slot_version: 1 }]),
      { day: '18/11', meal: 'dinner', persons: [{ person_id: 'S', slot_version: 0 }] }],
    ['sans repas', mardi([{ person_id: 'S', slot_version: 1 }]),
      { day: '2026-11-18', persons: [{ person_id: 'S', slot_version: 0 }] }],
  ])('refuse un envoi avec %s : donnees_invalides, sans garder l’identifiant', (_cas, from, to) => dans(async () => {
    await uneCase((await unePart({ due_on: '2026-11-21' })).id, { day: '2026-11-17' })
    const lisible = (bout: unknown) => JSON.parse(JSON.stringify(bout).replaceAll('"S"', `"${sam.userId}"`)
      .replaceAll('"L"', `"${lea}"`))

    expect(await deplace(lisible(from), lisible(to))).toEqual({ status: 'donnees_invalides' })
    expect(await operations()).toEqual([])
  }))

  it('rend introuvable une personne d’un autre foyer ou inconnue', () => dans(async () => {
    for (const personne of [voisin.userId, randomUUID()]) {
      expect(await deplace(bout('2026-11-17', 'dinner', [personne, 1]), bout('2026-11-18', 'dinner', [personne, 0])))
        .toEqual({ status: 'introuvable' })
    }
    expect(await operations()).toEqual([])
  }))

  it('rend aucun_foyer sans foyer ou sans personne connectée', () => dans(async () => {
    for (const qui of [orphelin, null]) {
      expect(await deplace(bout('2026-11-17', 'dinner', [sam.userId, 1]), bout('2026-11-18', 'dinner', [sam.userId, 0]),
        { qui })).toEqual({ status: 'aucun_foyer' })
    }
  }))

  it('est ouverte au seul rôle authenticated, sa fonction privée à aucun', async () => {
    const { rows } = await c.query(`select r.rolname,
        has_function_privilege(r.rolname, 'public.deplace_un_repas(uuid, jsonb, jsonb)', 'execute') as publique,
        has_function_privilege(r.rolname, 'private.convives_du_deplacement(jsonb, jsonb)', 'execute') as privee
      from pg_roles r where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
      order by r.rolname`)
    expect(rows).toEqual([
      { rolname: 'anon', publique: false, privee: false },
      { rolname: 'authenticated', publique: true, privee: false },
      { rolname: 'popote_api', publique: false, privee: false },
      { rolname: 'popote_internal', publique: false, privee: false },
      { rolname: 'service_role', publique: false, privee: false },
    ])
  })
})

describe('déplacer un repas, les verrous : jamais 40P01', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('deplace-un-repas-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  const deplaceDans = (o: pg.Client, from: Bout, to: Bout) => o.query('select public.deplace_un_repas($1, $2, $3) as r',
    [randomUUID(), JSON.stringify(from), JSON.stringify(to)])

  it('deux déplacements en sens contraires : le second attend le premier, puis voit la semaine changée', async () => {
    const lasagnes = await unePart({ due_on: '2026-11-21', foyer: s.householdId }, proprio)
    const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-21', foyer: s.householdId }, proprio)
    const mardi = await uneCase(lasagnes.id, { day: '2026-11-17', personne: s.userId, foyer: s.householdId }, proprio)
    const mercredi = await uneCase(gratin.id, { day: '2026-11-18', personne: s.userId, foyer: s.householdId }, proprio)
    // Mercredi tenu, comme par un « Mangé » en cours. Le premier part de mercredi : trié, il prend d'abord mardi, puis
    // attend ; sans tri, il attendrait mercredi les mains vides, le second prendrait mardi, et les deux se bloqueraient.
    const tenant = await ouvre(s.userId)
    await tenant.query(`select pg_advisory_xact_lock(hashtext('repas'), hashtext($1 || '2026-11-18diner'))`, [s.userId])
    const premier = await ouvre(s.userId)
    const p1 = suivie(deplaceDans(premier, bout('2026-11-18', 'dinner', [s.userId, mercredi.version]),
      bout('2026-11-17', 'dinner', [s.userId, mardi.version])))
    await attends(300)
    const second = await ouvre(l)
    const p2 = suivie(deplaceDans(second, bout('2026-11-17', 'dinner', [s.userId, mardi.version]),
      bout('2026-11-18', 'dinner', [s.userId, mercredi.version])))
    await attends(300)
    expect([p1.fini, p2.fini]).toEqual([false, false])

    await tenant.query('commit')
    expect((await p1.p).rows[0].r).toMatchObject({ status: 'ok' })
    await attends(300)
    expect(p2.fini, 'le second n’a pas attendu le premier').toBe(false)
    await premier.query('commit')
    expect((await p2.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
    await second.query('rollback')
    expect((await cases(s.householdId, proprio)).map(k => [k.day, k.portion_id]))
      .toEqual([['2026-11-17', gratin.id], ['2026-11-18', lasagnes.id]])
  })

  it('une case que l’ancienne appli crée à l’arrivée pendant le déplacement : il l’attend, puis semaine_changee, rien de perdu',
    async () => {
      const chili = await unePart({ label: 'Chili sin carne', due_on: '2026-11-25', foyer: s.householdId }, proprio)
      const vendredi = await uneCase(chili.id, { day: '2026-11-20', personne: s.userId, foyer: s.householdId }, proprio)
      // L'ancienne appli écrit la case sans le verrou du repas : seule l'unicité de la case la fait attendre.
      const ancienne = await connexion()
      ouvertes.push(ancienne)
      await ancienne.query('begin')
      await uneCase(null, { day: '2026-11-21', meal: 'dejeuner', personne: s.userId, foyer: s.householdId }, ancienne)
      const deplacement = await ouvre(s.userId)
      const r = suivie(deplaceDans(deplacement, bout('2026-11-20', 'dinner', [s.userId, vendredi.version]),
        bout('2026-11-21', 'lunch', [s.userId, 0])))
      await attends(300)
      expect(r.fini, 'le déplacement n’a pas attendu la case').toBe(false)
      await ancienne.query('commit')
      expect((await r.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
      await deplacement.query('rollback')
      expect((await cases(s.householdId, proprio)).filter(k => k.day >= '2026-11-20').map(k => [k.day, k.portion_id]))
        .toEqual([['2026-11-20', chili.id], ['2026-11-21', null]])
    })

  it('attend un « Mangé » du repas visé (la clé de note_un_repas), puis refuse : la semaine a changé', async () => {
    const dal = await unePart({ label: 'Dal de lentilles', due_on: '2026-11-21', foyer: s.householdId }, proprio)
    const lundi = await uneCase(dal.id, { day: '2026-11-16', personne: l, foyer: s.householdId }, proprio)
    const mange = await ouvre(l)
    expect((await mange.query(`select public.note_un_repas($1, '2026-11-15', 'diner', '2026-11-15', 'diner', null, $2) as r`,
      [randomUUID(), JSON.stringify([{ type: 'free', label: 'Soupe', kcal: 300, protein_g: 10, grams: null,
        estimated: true }])])).rows[0].r).toMatchObject({ status: 'ok' })
    const deplacement = await ouvre(s.userId)
    const r = suivie(deplaceDans(deplacement, bout('2026-11-16', 'dinner', [l, lundi.version]),
      bout('2026-11-15', 'dinner', [l, 0])))
    await attends(300)
    expect(r.fini, 'le déplacement n’a pas attendu le repas').toBe(false)
    await mange.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
    await deplacement.query('rollback')
  })
})
