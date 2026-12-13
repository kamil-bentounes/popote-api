/**
 * Noter et annuler pour un membre du foyer (plan Semaine et Frigo, W13 ; amendements A-1, A-2).
 * `public.note_un_repas_pour` est le corps de `note_un_repas` (`private.ecrit_un_repas`) pour un membre du foyer : la
 * saisie est la sienne, notée par qui note. `public.annule_une_saisie` annule aussi la saisie d'un membre du foyer. A-1 :
 * une part à jeter ne se mange pas, sauf sur le repas passé où elle était prévue.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris). Jeudi soir est donc passé, vendredi midi ne l'est pas.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const MAINTENANT = '2026-11-20T10:00:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `noter-pour-l-autre-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('noter-pour-l-autre-sam')
  voisin = await makeActor('noter-pour-l-autre-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  await c.end()
})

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

/** Une part au frigo, cuite le samedi 14, bonne jusqu'à `due_on`. */
async function unePart(label: string, due_on: string) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, due_on, cooked_on)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, '2026-11-14')
    returning id`, [sam.householdId, label, due_on])
  return p.id as string
}

/** Une case prévue, écrite comme l'ancienne appli l'écrit. */
async function uneCase(personne: string, day: string, meal: string, portion: string) {
  await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5)`, [sam.householdId, personne, day, meal, portion])
}

async function laCase(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select state, portion_id, catchup_skipped, away from public.meal_slot
    where user_profile_id = $1 and day = $2 and meal = $3`, [personne, day, meal])
  return rows[0] as R | undefined
}

async function etatDeLaPart(id: string) {
  const { rows: [p] } = await c.query('select state, location from public.portion where id = $1', [id])
  return p as R
}

async function saisies(personne: string) {
  const { rows } = await c.query(`select day, meal, kind, noted_by, portion_id, prev_portion_id, prev_state, slot_created,
      cancelled_at is not null as annulee
    from public.meal_entry where person_id = $1 order by created_at, id`, [personne])
  return rows
}

const mange = (portion: string) => JSON.stringify([{ type: 'planned_dish', portion_id: portion }])
const soupe = JSON.stringify([{ type: 'free', label: 'Soupe', kcal: 300, protein_g: 10, grams: null, estimated: true }])

const notePour = (personne: string, day: string, meal: string, items: string,
  { id = randomUUID(), habit = null as string | null, ...appel }: Appel & { id?: string, habit?: string | null } = {}) =>
  comme(`select public.note_un_repas_pour($1, $2, $3, $4, '2026-11-20', 'dejeuner', $5, $6) as r`,
    [personne, id, day, meal, habit, items], appel)

const noteMoi = (day: string, meal: string, items: string,
  { id = randomUUID(), ...appel }: Appel & { id?: string } = {}) =>
  comme(`select public.note_un_repas($1, $2, $3, '2026-11-20', 'dejeuner', null, $4) as r`, [id, day, meal, items], appel)

const annule = (entry: string, entryVersion = 1, appel: Appel = {}) =>
  comme(`select public.annule_une_saisie($1, $2, '2026-11-20', 'dejeuner') as r`, [entry, entryVersion], appel)

describe('noter pour l’autre', () => {
  it('Sam note le plat prévu de Léa : la saisie est à elle, notée par lui, et l’écran rendu est celui de Sam', () =>
    dans(async () => {
      const curry = await unePart('Curry de pois chiches', '2026-11-22')
      await uneCase(lea, '2026-11-19', 'diner', curry)

      const r = await notePour(lea, '2026-11-19', 'diner', mange(curry))

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', entry: { kind: 'meal', day: '2026-11-19', meal: 'dinner' } })
      expect(r.today).toBeDefined()
      expect(await saisies(lea)).toEqual([expect.objectContaining({ kind: 'meal', noted_by: sam.userId })])
      expect(await laCase(lea, '2026-11-19', 'diner')).toMatchObject({ state: 'mange', portion_id: curry })
      expect(await laCase(sam.userId, '2026-11-19', 'diner')).toBeUndefined()
    }))

  it('refuse un membre d’un autre foyer ou inconnu, avec le même statut et sans l’écran', () => dans(async () => {
    expect(await notePour(voisin.userId, '2026-11-19', 'diner', soupe)).toEqual({ status: 'introuvable' })
    expect(await notePour(randomUUID(), '2026-11-19', 'diner', soupe)).toEqual({ status: 'introuvable' })
    expect(await notePour(lea, '2026-11-19', 'diner', soupe, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
  }))

  it('le même identifiant renvoyé par Léa pour elle-même n’est pas le même envoi', () => dans(async () => {
    const id = randomUUID()
    expect(await notePour(lea, '2026-11-19', 'diner', soupe, { id })).toMatchObject({ status: 'ok', outcome: 'done' })
    expect(await notePour(lea, '2026-11-19', 'diner', soupe, { id })).toMatchObject({ status: 'ok',
      outcome: 'already_done' })
    expect(await noteMoi('2026-11-19', 'diner', soupe, { id, qui: lea }))
      .toMatchObject({ status: 'identifiant_deja_utilise' })
  }))

  it('l’habitude reprise est celle de qui note, jamais celle de l’autre', () => dans(async () => {
    const habitude = async (personne: string) => (await c.query(`insert into public.habit
        (id, household_id, person_id, name, times_used, created_at)
      values (gen_random_uuid(), $1, $2, 'Petit-déj', 0, now()) returning id`, [sam.householdId, personne]))
      .rows[0].id as string
    const deSam = await habitude(sam.userId)
    const deLea = await habitude(lea)

    expect(await notePour(lea, '2026-11-19', 'diner', soupe, { habit: deLea })).toEqual({ status: 'donnees_invalides' })
    expect(await notePour(lea, '2026-11-19', 'diner', soupe, { habit: deSam })).toMatchObject({ status: 'ok' })
    const { rows } = await c.query('select times_used from public.habit where id = $1', [deSam])
    expect(rows).toEqual([{ times_used: 1 }])
  }))

  it('A-1 : une part à jeter ne se note pas sur un repas à venir ; sur un repas passé où elle était prévue, si', () =>
    dans(async () => {
      const dal = await unePart('Dal', '2026-11-20')
      const midi = await unePart('Dal', '2026-11-20')
      await uneCase(lea, '2026-11-19', 'diner', dal)
      await uneCase(lea, '2026-11-20', 'dejeuner', midi)

      expect(await notePour(lea, '2026-11-20', 'dejeuner', mange(midi)))
        .toMatchObject({ status: 'part_non_eligible' })
      expect(await notePour(lea, '2026-11-20', 'dejeuner', JSON.stringify([{ type: 'stock_dish',
        dish: { recipe_id: null, label: 'Dal', location: 'frigo', state: 'au_frais' } }])))
        .toMatchObject({ status: 'part_non_eligible' })
      expect(await notePour(lea, '2026-11-19', 'diner', mange(dal))).toMatchObject({ status: 'ok' })
      expect(await etatDeLaPart(midi)).toMatchObject({ state: 'au_frais' })
    }))

  it('la saisie garde qui l’a notée ; quand ce profil part, elle reste, sans auteur', () => dans(async () => {
    const tom = await unMembre(sam, 'Tom')
    await notePour(lea, '2026-11-19', 'diner', soupe, { qui: tom })
    await c.query('savepoint garde')
    await expect(c.query('update public.meal_entry set noted_by = $1 where person_id = $2', [sam.userId, lea]))
      .rejects.toThrow('saisie_figee')
    await c.query('rollback to savepoint garde')

    await c.query('delete from public.user_profile where id = $1', [tom])

    expect(await saisies(lea)).toEqual([expect.objectContaining({ kind: 'meal', noted_by: null })])
  }))
})

describe('annuler pour l’autre', () => {
  it('Sam annule la saisie de Léa ; un membre d’un autre foyer ne la trouve pas', () => dans(async () => {
    const curry = await unePart('Curry de pois chiches', '2026-11-22')
    await uneCase(lea, '2026-11-19', 'diner', curry)
    const { entry } = await notePour(lea, '2026-11-19', 'diner', mange(curry), { qui: lea })

    expect(await annule(entry.id, 1, { qui: voisin.userId })).toEqual({ status: 'saisie_introuvable' })
    expect(await annule(entry.id)).toMatchObject({ status: 'ok', restored_planned: true,
      entry: { id: entry.id, kind: 'meal', cancelled: true } })

    expect(await laCase(lea, '2026-11-19', 'diner')).toMatchObject({ state: 'prevu', portion_id: curry })
    expect(await etatDeLaPart(curry)).toMatchObject({ state: 'au_frais' })
  }))
})

describe('les droits', () => {
  it('noter pour l’autre est ouvert au seul rôle authenticated ; le corps et le cœur d’« annuler », à aucun', async () => {
    const { rows } = await c.query(`select f.nom, r.rolname
      from pg_roles r
      cross join (values ('public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb)'),
                         ('private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)'),
                         ('private.rend_le_repas_mange(uuid)')) as f (nom)
      where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
        and has_function_privilege(r.rolname, f.nom, 'execute')
      order by f.nom, r.rolname`)
    expect(rows).toEqual([
      { nom: 'public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb)', rolname: 'authenticated' },
    ])
  })
})
