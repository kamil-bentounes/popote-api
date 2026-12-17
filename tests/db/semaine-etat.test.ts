/**
 * La semaine en une lecture : `public.semaine_etat()` (plan Semaine et Frigo, W7b, MS4a2 ; spec § 4.4, § 4.5, § 5).
 *
 * Les 14 jours (7 passés, aujourd'hui, 6 à venir) des membres du foyer, leurs cases et leurs cartes, les jours que
 * j'ai marqués, les parts neuves et la bulle (la première des six situations qui s'applique). La fonction lit l'heure
 * de la base (`popote.maintenant`) et l'appelant (`auth.uid()`) : chaque cas les pose, en rôle `authenticated`, dans
 * une transaction annulée.
 *
 * « Maintenant » est le dimanche 15 novembre 2026 à 17 h 30 (Paris = UTC+1) : la capture de référence du plan.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, reculeLArrivee } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'
const AUJOURDHUI = '2026-11-15'
const DEMAIN = '2026-11-16'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
/** La photo d'une recette ne s'écrit que par le service (`tg_recipe_photo`) : elle naît hors des transactions. */
let recetteEnPhoto: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('semaine-sam')
  voisin = await makeActor('semaine-voisin')
  orphelin = (await makeOrphan()).userId
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `semaine-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
  await reculeLArrivee(c, sam.userId, voisin.userId, lea)
  const { data: r, error: e } = await db.from('recipe')
    .insert({ title: 'Lasagnes', freezable: true, image_url: 'https://exemple.test/lasagnes.jpg' }).select('id').single()
  expect(e).toBeNull()
  recetteEnPhoto = r!.id
})
afterAll(async () => {
  await admin().from('recipe').delete().eq('id', recetteEnPhoto)
  await c.end()
})

type Etat = Record<string, any>

/** L'écran tel que la route le lit : `prepare` écrit en propriétaire, puis l'appelant lit, dans la même transaction. */
async function semaine(prepare: () => Promise<void> = async () => {}, { instant = MAINTENANT, appelant = sam.userId } = {}) {
  await c.query('begin')
  try {
    await prepare()
    await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: appelant, role: 'authenticated' }), instant])
    await c.query('set local role authenticated')
    return (await c.query('select public.semaine_etat() as etat')).rows[0].etat as Etat | null
  } finally {
    await c.query('rollback')
  }
}

const jour = (e: Etat, day: string) => e.days.find((d: Etat) => d.day === day)
const repas = (e: Etat, day: string, meal = 'dinner') => jour(e, day).meals.find((m: Etat) => m.meal === meal)
const caseDe = (e: Etat, day: string, meal = 'dinner', personne = sam.userId) =>
  repas(e, day, meal).slots.find((s: Etat) => s.person_id === personne)

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, cooked_on?: string,
  created_at?: string, recette?: string | null, pour?: string | null, foyer?: string, plat?: string | null }
async function unePart({ label = 'Lasagnes aux légumes', location = 'frigo', state = 'au_frais', due_on,
  cooked_on = '2026-11-14', created_at = '2026-11-14T19:00:00Z', recette = null, pour = null,
  foyer = sam.householdId, plat = null }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       created_at, recipe_id, for_user_id, dish_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, $6, $7, $8, $9, $10)
    returning id, dish_id, version`, [foyer, label, location, state, due_on, cooked_on, created_at, recette, pour, plat])
  return p as { id: string, dish_id: string, version: number }
}

async function uneRecette(freezable: boolean | null) {
  const { rows: [r] } = await c.query(
    `insert into public.recipe (title, freezable) values ('Lasagnes', $1) returning id`, [freezable])
  return r.id as string
}

type Case = { day: string, meal?: string, state?: string, away?: boolean, catchup_skipped?: boolean, personne?: string,
  set_by?: string }
async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', away = false,
  catchup_skipped = false, personne = sam.userId, set_by }: Case) {
  const { rows: [s] } = await c.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away, catchup_skipped, set_by)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-12T19:00Z' end, $6, $7, $8, $9)
    returning id`, [sam.householdId, personne, day, meal, state, portion, away, catchup_skipped, set_by ?? null])
  return s.id as string
}

async function unExtra(slot: string, label: string, planifie: boolean, created_at = '2026-11-14T10:00:00Z') {
  await c.query(`insert into public.meal_extra (household_id, meal_slot_id, label, kcal, planifie, created_at)
    values ($1, $2, $3, 0, $4, $5)`, [sam.householdId, slot, label, planifie, created_at])
}

/**
 * Une saisie de mon dîner, plusieurs aliments dits d'un coup : leurs extras naissent dans la même transaction (même
 * `planifie`, même `created_at`). Leurs identifiants vont à rebours de l'ordre dit, ce que le hasard des uuid donne
 * une fois sur deux.
 */
async function uneSaisie(slot: string, day: string, labels: string[]) {
  const entry = crypto.randomUUID()
  await c.query(`insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)
    values ($1, $2, $3, $4, 'diner', 'meal', true, $5)`,
  [entry, sam.householdId, sam.userId, day, '\\x' + 'ab'.repeat(32)])
  for (const [rang, label] of labels.entries()) {
    const extra = `${String(labels.length - rang).padStart(8, '0')}-0000-4000-8000-000000000000`
    await c.query(`insert into public.meal_extra (id, household_id, meal_slot_id, label, kcal, planifie, created_at)
      values ($1, $2, $3, $4, 0, false, '2026-11-14T20:00:00Z')`, [extra, sam.householdId, slot, label])
    await c.query(`insert into public.meal_entry_line (entry_id, extra_id, item_index) values ($1, $2, $3)`,
      [entry, extra, rang])
  }
}

const jourMarque = (day: string, personne = sam.userId) => c.query(
  `insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, '2026-11-15T09:00Z')`, [personne, day])

const reponduAuPlacement = (at = '2026-11-15T12:00:00Z') => c.query(
  `insert into public.placement_state (household_id, answered_at) values ($1, $2)
   on conflict (household_id) do update set answered_at = excluded.answered_at`, [sam.householdId, at])

const reglage = (lunch: boolean, dinner: boolean, personne = sam.userId) => c.query(
  `insert into public.meal_fill_setting (person_id, household_id, lunch, dinner) values ($1, $2, $3, $4)`,
  [personne, sam.householdId, lunch, dinner])

/** Tous mes repas passés de la fenêtre sont notés « rien mangé » : la bulle 4 se tait. */
async function toutEstNote(jusqua = '2026-11-15T17:30:00+01:00') {
  await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state)
    select $1, $2, d::date, m, 'saute'
      from generate_series(date '2026-11-08', date '2026-11-15', interval '1 day') d, unnest(array['dejeuner', 'diner']) m
     where private.fin_du_repas(d::date, m) <= $3::timestamptz`, [sam.householdId, sam.userId, jusqua])
}

async function unAvis(dish: string, { day = DEMAIN, meal = 'diner', owner = sam.userId, taken_by = lea as string | null,
  created_at = '2026-11-15T13:00:00Z', read_at = null as string | null } = {}) {
  const id = crypto.randomUUID()
  await c.query(`insert into public.portion_taken_notice (id, household_id, owner_id, taken_by, dish_id, day, meal,
      created_at, read_at) values ($1, $2, $3, $4, $5, $6, $7, $8, $9)`,
  [id, sam.householdId, owner, taken_by, dish, day, meal, created_at, read_at])
  return id
}

/** Une semaine calme : placement répondu, tout noté, mes soirs prévus jusqu'à mardi (parts réservées). */
async function semaineCalme() {
  await reponduAuPlacement()
  await toutEstNote()
  for (const day of [AUJOURDHUI, DEMAIN, '2026-11-17']) {
    await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day })
  }
}

/** Léa a mangé ma part du soir `day` (un `label`) : ma case est partie, la part réservée de `semaineCalme` aussi. */
async function partPrise(label: string, day = DEMAIN) {
  const { rows: [s] } = await c.query(`delete from public.meal_slot where user_profile_id = $1 and day = $2
    and meal = 'diner' returning portion_id`, [sam.userId, day])
  await c.query('delete from public.portion where id = $1', [s.portion_id])
  return unePart({ label, due_on: '2026-11-18', state: 'mangee' })
}

describe('la forme', () => {
  it('sans rien : moi, les membres, 14 jours de midis et soirs vides, rien de neuf', async () => {
    const e = (await semaine())!
    expect(e.today).toBe(AUJOURDHUI)
    expect(new Date(e.server_now).toISOString()).toBe('2026-11-15T16:30:00.000Z')
    expect(e.me).toBe(sam.userId)
    expect(e.people).toEqual([
      { person_id: sam.userId, first_name: 'semaine-sam', color_slot: 1 },
      { person_id: lea, first_name: 'Léa', color_slot: 2 },
    ])
    expect(e.days.map((d: Etat) => d.day)).toEqual([
      '2026-11-08', '2026-11-09', '2026-11-10', '2026-11-11', '2026-11-12', '2026-11-13', '2026-11-14',
      AUJOURDHUI, DEMAIN, '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20', '2026-11-21'])
    for (const d of e.days) {
      expect(d).toMatchObject({ editable: true, marked: false })
      expect(d.meals.map((m: Etat) => m.meal)).toEqual(['lunch', 'dinner'])
      for (const m of d.meals) {
        expect(m.cards).toEqual([])
        expect(m.slots.map((s: Etat) => s.person_id)).toEqual([sam.userId, lea])
        for (const s of m.slots) {
          expect(s).toEqual({ person_id: s.person_id, version: 0, state: 'nothing_planned', needs_noting: m.passed,
            plan: null, set_by: null, skipped: false })
        }
      }
    }
    expect(repas(e, AUJOURDHUI, 'lunch').passed).toBe(true)
    expect(repas(e, AUJOURDHUI, 'dinner').passed).toBe(false)
    expect(repas(e, '2026-11-14', 'dinner').passed).toBe(true)
    expect(e.fresh).toEqual({ count: 0, cursor: null })
  })

  it('les couleurs suivent l’arrivée dans le foyer', async () => {
    const e = (await semaine(async () => {
      await c.query(`update public.user_profile set created_at = '2020-01-01T00:00Z' where id = $1`, [lea])
    }))!
    expect(e.people.map((p: Etat) => [p.first_name, p.color_slot])).toEqual([['Léa', 1], ['semaine-sam', 2]])
    expect(repas(e, AUJOURDHUI).slots.map((s: Etat) => s.person_id)).toEqual([lea, sam.userId])
  })

  it('sans foyer, rien ; sans connexion, rien', async () => {
    expect(await semaine(undefined, { appelant: orphelin })).toBeNull()
    await c.query('begin')
    try {
      await c.query(`select set_config('popote.maintenant', $1, true)`, [MAINTENANT])
      await c.query('set local role authenticated')
      expect((await c.query('select public.semaine_etat() as etat')).rows[0].etat).toBeNull()
    } finally {
      await c.query('rollback')
    }
  })

  it('anon ne l’exécute pas', async () => {
    await c.query('begin')
    try {
      await c.query('set local role anon')
      await expect(c.query('select public.semaine_etat()')).rejects.toThrow(/permission denied/)
    } finally {
      await c.query('rollback')
    }
  })

  it('un foyer d’une personne : une case par repas, rien du foyer voisin', async () => {
    const e = (await semaine(async () => {
      await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: AUJOURDHUI })
    }, { appelant: voisin.userId }))!
    expect(e.people).toEqual([{ person_id: voisin.userId, first_name: 'semaine-voisin', color_slot: 1 }])
    expect(repas(e, AUJOURDHUI).slots).toEqual([expect.objectContaining({ person_id: voisin.userId,
      state: 'nothing_planned' })])
    expect(repas(e, AUJOURDHUI).cards).toEqual([])
  })

  it('l’heure est celle de la base : à minuit passé, la fenêtre avance d’un jour', async () => {
    const e = (await semaine(undefined, { instant: '2026-11-16T00:05:00+01:00' }))!
    expect(e.today).toBe(DEMAIN)
    expect(e.days[0].day).toBe('2026-11-09')
    expect(e.days[13].day).toBe('2026-11-22')
    expect(repas(e, AUJOURDHUI).passed).toBe(true)
  })
})

describe('les cases : l’état et le plan de chaque repas', () => {
  it('une part prévue : son plat (nom court, image), la part, pour qui, son nom entier', async () => {
    let part: { id: string, dish_id: string }
    const e = (await semaine(async () => {
      part = await unePart({ due_on: '2026-11-18', recette: recetteEnPhoto, pour: lea })
      await uneCase(part.id, { day: DEMAIN, personne: lea, set_by: sam.userId })
    }))!
    expect(caseDe(e, DEMAIN, 'dinner', lea)).toEqual({ person_id: lea, version: 1, state: 'planned', needs_noting: false,
      plan: { kind: 'portion', dish: { dish_id: part!.dish_id, short_name: 'Lasagnes aux légumes', image_id: recetteEnPhoto },
        portion_id: part!.id, for_person_id: lea, label: 'Lasagnes aux légumes' },
      set_by: sam.userId, skipped: false })
  })

  it('une recette sans image, ou pas de recette : pas d’image', async () => {
    const e = (await semaine(async () => {
      await uneCase((await unePart({ due_on: '2026-11-18', recette: await uneRecette(true) })).id, { day: DEMAIN })
      await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: DEMAIN, personne: lea })
    }))!
    expect(caseDe(e, DEMAIN).plan.dish.image_id).toBeNull()
    expect(caseDe(e, DEMAIN, 'dinner', lea).plan.dish.image_id).toBeNull()
  })

  it('« Resto » prévu : autre chose, son mot', async () => {
    const e = (await semaine(async () => {
      await unExtra(await uneCase(null, { day: DEMAIN }), 'Resto', true)
    }))!
    expect(caseDe(e, DEMAIN)).toMatchObject({ state: 'planned', plan: { kind: 'other', label: 'Resto' } })
  })

  it('mangé : la part ; autre chose : le premier noté, avant le mot prévu ; rien mangé et pas là : pas de plan', async () => {
    let part = ''
    const e = (await semaine(async () => {
      part = (await unePart({ due_on: '2026-11-16', state: 'mangee' })).id
      await uneCase(part, { day: '2026-11-13', state: 'mange' })
      const autre = await uneCase(null, { day: '2026-11-13', state: 'mange', personne: lea })
      await unExtra(autre, 'Resto', true, '2026-11-12T10:00:00Z')
      await unExtra(autre, 'Kebab-frites', false, '2026-11-13T20:00:00Z')
      await unExtra(autre, 'Glace', false, '2026-11-13T21:00:00Z')
      await uneCase(null, { day: '2026-11-14', state: 'saute' })
      await uneCase(null, { day: '2026-11-14', away: true, personne: lea })
    }))!
    expect(caseDe(e, '2026-11-13')).toMatchObject({ state: 'eaten', needs_noting: false,
      plan: { kind: 'portion', portion_id: part, label: 'Lasagnes aux légumes' } })
    expect(caseDe(e, '2026-11-13', 'dinner', lea)).toMatchObject({ state: 'eaten_other',
      plan: { kind: 'other', label: 'Kebab-frites' } })
    expect(caseDe(e, '2026-11-14')).toMatchObject({ state: 'nothing_eaten', plan: null, needs_noting: false })
    expect(caseDe(e, '2026-11-14', 'dinner', lea)).toMatchObject({ state: 'away', plan: null, needs_noting: true })
  })

  it('mangé autre chose sans rien de noté (l’ancienne appli) : pas de plan', async () => {
    const e = (await semaine(async () => { await uneCase(null, { day: '2026-11-13', state: 'mange' }) }))!
    expect(caseDe(e, '2026-11-13')).toMatchObject({ state: 'eaten_other', plan: null })
  })

  it('« Je ne sais plus » : `skipped`, plus à noter', async () => {
    const e = (await semaine(async () => { await uneCase(null, { day: '2026-11-13', catchup_skipped: true }) }))!
    expect(caseDe(e, '2026-11-13')).toMatchObject({ skipped: true, needs_noting: false })
  })

  it('un nom de plat avec du HTML ressort tel quel', async () => {
    const e = (await semaine(async () => {
      await uneCase((await unePart({ label: '<b>Gratin</b> & "co"', due_on: '2026-11-18' })).id, { day: DEMAIN })
    }))!
    expect(caseDe(e, DEMAIN).plan).toMatchObject({ label: '<b>Gratin</b> & "co"',
      dish: { short_name: '<b>Gratin</b> & "co"' } })
  })
})

describe('les cartes', () => {
  it('deux personnes, le même plat, le même repas : une carte, dans l’ordre des couleurs', async () => {
    let plat = ''
    const e = (await semaine(async () => {
      const a = await unePart({ due_on: '2026-11-18' })
      plat = a.dish_id
      await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: DEMAIN, personne: lea })
      await uneCase(a.id, { day: DEMAIN })
    }))!
    expect(repas(e, DEMAIN).cards).toEqual([
      { person_ids: [sam.userId, lea], kind: 'portion', dish_id: plat, from_other: [], label: null }])
  })

  it('le même plat sous deux noms (une part renommée) : une carte', async () => {
    const e = (await semaine(async () => {
      const a = await unePart({ due_on: '2026-11-18' })
      await uneCase(a.id, { day: DEMAIN })
      await uneCase((await unePart({ label: 'Lasagnes de Léa', due_on: '2026-11-18', plat: a.dish_id })).id,
        { day: DEMAIN, personne: lea })
    }))!
    expect(repas(e, DEMAIN).cards).toEqual([expect.objectContaining({ person_ids: [sam.userId, lea] })])
  })

  it('deux plats : deux cartes ; la part dressée pour l’autre est dans `from_other`', async () => {
    let lasagnes = ''
    let gratin = ''
    const e = (await semaine(async () => {
      const l = await unePart({ due_on: '2026-11-18', pour: lea })
      const g = await unePart({ label: 'Gratin', due_on: '2026-11-18', pour: lea })
      lasagnes = l.dish_id
      gratin = g.dish_id
      await uneCase(l.id, { day: DEMAIN })
      await uneCase(g.id, { day: DEMAIN, personne: lea })
    }))!
    expect(repas(e, DEMAIN).cards).toEqual([
      { person_ids: [sam.userId], kind: 'portion', dish_id: lasagnes, from_other: [sam.userId], label: null },
      { person_ids: [lea], kind: 'portion', dish_id: gratin, from_other: [], label: null }])
  })

  it('« Resto » pour les deux : une carte autre chose ; « pas là », rien mangé et rien de prévu : pas de carte', async () => {
    const e = (await semaine(async () => {
      await unExtra(await uneCase(null, { day: DEMAIN }), 'Resto', true)
      await unExtra(await uneCase(null, { day: DEMAIN, personne: lea }), 'Resto', true)
      await uneCase(null, { day: '2026-11-17', away: true })
      await uneCase(null, { day: '2026-11-14', state: 'saute' })
    }))!
    expect(repas(e, DEMAIN).cards).toEqual([{ person_ids: [sam.userId, lea], kind: 'other', text: 'Resto', label: null }])
    expect(repas(e, '2026-11-17').cards).toEqual([])
    expect(repas(e, '2026-11-14').cards).toEqual([])
  })

  it('le même plat, l’un a mangé, l’autre pas encore noté : deux cartes (l’une cochée)', async () => {
    const e = (await semaine(async () => {
      await uneCase((await unePart({ due_on: '2026-11-16', state: 'mangee' })).id, { day: '2026-11-14', state: 'mange' })
      await uneCase((await unePart({ due_on: '2026-11-16' })).id, { day: '2026-11-14', personne: lea })
    }))!
    expect(repas(e, '2026-11-14').cards.map((k: Etat) => [k.person_ids, k.label])).toEqual([
      [[sam.userId], { code: 'eaten' }], [[lea], null]])
  })

  it('autre chose mangé : une carte cochée', async () => {
    const e = (await semaine(async () => {
      await unExtra(await uneCase(null, { day: '2026-11-14', state: 'mange' }), 'Kebab', false)
    }))!
    expect(repas(e, '2026-11-14').cards).toEqual([{ person_ids: [sam.userId], kind: 'other', text: 'Kebab',
      label: { code: 'eaten' } }])
  })

  it('autre chose noté en plusieurs aliments d’un coup : la carte porte le premier dit, quel que soit son identifiant',
    async () => {
      const e = (await semaine(async () => {
        const diner = await uneCase(null, { day: '2026-11-14', state: 'mange' })
        await uneSaisie(diner, '2026-11-14', ['Omelette', 'Yaourt'])
      }))!
      expect(caseDe(e, '2026-11-14')).toMatchObject({ state: 'eaten_other',
        plan: { kind: 'other', label: 'Omelette' } })
      expect(repas(e, '2026-11-14').cards).toMatchObject([{ kind: 'other', text: 'Omelette' }])
    })

  describe('les étiquettes', () => {
    const etiquette = async (part: Part, day: string, meal = 'diner', instant = MAINTENANT) => {
      const e = (await semaine(async () => {
        await uneCase((await unePart(part)).id, { day, meal })
      }, { instant }))!
      return repas(e, day, meal === 'diner' ? 'dinner' : 'lunch').cards[0].label
    }

    it('congelée, prévue demain : à sortir la veille (aujourd’hui)', async () => {
      expect(await etiquette({ location: 'congelateur', due_on: '2027-01-30' }, DEMAIN, 'dejeuner'))
        .toEqual({ code: 'to_take_out', day: AUJOURDHUI })
    })

    it('congelée, prévue mercredi : à sortir mardi', async () => {
      expect(await etiquette({ location: 'congelateur', due_on: '2027-01-30' }, '2026-11-18'))
        .toEqual({ code: 'to_take_out', day: '2026-11-17' })
    })

    it('congelée, prévue ce soir : encore congelée', async () => {
      expect(await etiquette({ location: 'congelateur', due_on: '2027-01-30' }, AUJOURDHUI)).toEqual({ code: 'still_frozen' })
    })

    it('du frigo, à son dernier jour, ce soir : à manger aujourd’hui ; demain, rien (elle aura quitté le repas)',
      async () => {
        expect(await etiquette({ due_on: DEMAIN }, AUJOURDHUI)).toEqual({ code: 'eat_today' })
        expect(await etiquette({ due_on: '2026-11-17' }, DEMAIN)).toBeNull()
      })

    it('sortie, prévue demain : sortie', async () => {
      expect(await etiquette({ state: 'decongelee', due_on: '2026-11-17' }, DEMAIN)).toEqual({ code: 'taken_out' })
    })

    it('sortie, à son dernier jour, ce soir : à manger aujourd’hui l’emporte', async () => {
      expect(await etiquette({ state: 'decongelee', due_on: DEMAIN }, AUJOURDHUI)).toEqual({ code: 'eat_today' })
    })

    it('le dernier jour, midi passé et pas noté : plus « à manger aujourd’hui »', async () => {
      expect(await etiquette({ due_on: DEMAIN }, AUJOURDHUI, 'dejeuner')).toBeNull()
    })

    it('du frigo, encore 3 jours : pas d’étiquette', async () => {
      expect(await etiquette({ due_on: '2026-11-18' }, DEMAIN)).toBeNull()
    })
  })
})

describe('les jours marqués « je ne note pas ce jour » (critère 42)', () => {
  it('mon jour marqué porte l’étiquette ; celui de Léa ne marque pas le mien', async () => {
    const e = (await semaine(async () => {
      await jourMarque('2026-11-13')
      await jourMarque('2026-11-12', lea)
    }))!
    expect(e.days.filter((d: Etat) => d.marked).map((d: Etat) => d.day)).toEqual(['2026-11-13'])
  })
})

describe('la bulle', () => {
  describe('6 · tout est prévu', () => {
    it('le prochain repas prévu, et jusqu’où c’est prévu : le dernier avant le premier soir vide', async () => {
      let part = ''
      const e = (await semaine(async () => {
        await semaineCalme()
        await uneCase(null, { day: '2026-11-19', away: true })
        part = (await c.query(`select portion_id from public.meal_slot where user_profile_id = $1 and day = $2
          and meal = 'diner'`, [sam.userId, AUJOURDHUI])).rows[0].portion_id
      }))!
      expect(e.bubble).toEqual({ kind: 'all_set',
        next: { day: AUJOURDHUI, meal: 'dinner', plan: expect.objectContaining({ kind: 'portion', portion_id: part }) },
        covered_until: { day: '2026-11-17', meal: 'dinner' } })
    })

    it('un repas prévu déjà passé (« Je ne sais plus ») n’est pas le prochain', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        await c.query(`delete from public.meal_slot where user_profile_id = $1 and day = $2 and meal = 'dejeuner'`,
          [sam.userId, AUJOURDHUI])
        await unExtra(await uneCase(null, { day: AUJOURDHUI, meal: 'dejeuner', catchup_skipped: true }), 'Cantine', true)
      }))!
      expect(caseDe(e, AUJOURDHUI, 'lunch')).toMatchObject({ state: 'planned', needs_noting: false })
      expect(e.bubble).toMatchObject({ kind: 'all_set', next: { day: AUJOURDHUI, meal: 'dinner' } })
    })

    it('« Resto » et « pas là » couvrent un soir ; un midi prévu hors réglage compte aussi', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        await unExtra(await uneCase(null, { day: '2026-11-18' }), 'Resto', true)
        await uneCase(null, { day: '2026-11-19', away: true })
        await unExtra(await uneCase(null, { day: '2026-11-20', meal: 'dejeuner' }), 'Cantine', true)
      }))!
      expect(e.bubble.covered_until).toEqual({ day: '2026-11-20', meal: 'lunch' })
    })

    it('tous mes soirs prévus jusqu’au bout : couvert jusqu’au dernier soir de la fenêtre', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        for (const day of ['2026-11-18', '2026-11-19', '2026-11-20', '2026-11-21']) {
          await uneCase(null, { day, away: true })
        }
      }))!
      expect(e.bubble.covered_until).toEqual({ day: '2026-11-21', meal: 'dinner' })
    })

    it('rien à remplir et rien de prévu : ni prochain repas ni couverture', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
        await reglage(false, false)
      }))!
      expect(e.bubble).toEqual({ kind: 'all_set', next: null, covered_until: null })
    })

  })

  describe('5 · un repas à remplir vide d’ici demain soir', () => {
    it('demain soir vide : la bulle le dit, avec ce soir', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
        await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: AUJOURDHUI })
      }))!
      expect(e.bubble).toEqual({ kind: 'empty_meal_ahead',
        next_planned: { day: AUJOURDHUI, meal: 'dinner', plan: expect.objectContaining({ kind: 'portion' }) },
        empty: { day: DEMAIN, meal: 'dinner' } })
    })

    it('ce soir vide, rien de prévu : le premier vide, sans plat', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
      }))!
      expect(e.bubble).toEqual({ kind: 'empty_meal_ahead', next_planned: null,
        empty: { day: AUJOURDHUI, meal: 'dinner' } })
    })

    it('qui ne remplit que ses soirs n’est jamais interrogé sur ses midis ; avec « Les midis », il l’est', async () => {
      const soirs = (await semaine(async () => { await semaineCalme() }))!
      expect(soirs.bubble.kind).toBe('all_set')
      const midis = (await semaine(async () => {
        await semaineCalme()
        await reglage(true, true)
      }))!
      expect(midis.bubble).toMatchObject({ kind: 'empty_meal_ahead', empty: { day: DEMAIN, meal: 'lunch' } })
    })

    it('après-demain soir vide : hors de portée, tout est prévu', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
        for (const day of [AUJOURDHUI, DEMAIN]) await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day })
      }))!
      expect(e.bubble).toMatchObject({ kind: 'all_set', covered_until: { day: DEMAIN, meal: 'dinner' } })
    })

    it('le prochain repas prévu est le mien, pas celui de Léa', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
        await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: AUJOURDHUI, personne: lea })
        await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: DEMAIN })
      }))!
      expect(e.bubble).toMatchObject({ kind: 'empty_meal_ahead', next_planned: { day: DEMAIN, meal: 'dinner' },
        empty: { day: AUJOURDHUI, meal: 'dinner' } })
    })

    it('les repas vides de Léa ne sont pas les miens', async () => {
      const e = (await semaine(async () => { await semaineCalme() }))!
      expect(caseDe(e, DEMAIN, 'dinner', lea).state).toBe('nothing_planned')
      expect(e.bubble.kind).toBe('all_set')
    })
  })

  describe('4 · des repas passés pas notés', () => {
    it('compte mes repas à rattraper (« pas là » compris), du plus ancien au plus récent', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
        await c.query(`delete from public.meal_slot where user_profile_id = $1 and day in ('2026-11-10', '2026-11-14')
          and meal = 'diner'`, [sam.userId])
        await uneCase(null, { day: '2026-11-14', away: true })
      }))!
      expect(e.bubble).toEqual({ kind: 'uncaught_meals', count: 2, oldest_day: '2026-11-10', newest_day: '2026-11-14' })
    })

    it('un jour marqué, « Je ne sais plus » et les repas de Léa ne comptent pas', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
        await c.query(`delete from public.meal_slot where user_profile_id = $1 and day in ('2026-11-12', '2026-11-13')`,
          [sam.userId])
        await jourMarque('2026-11-12')
        await uneCase(null, { day: '2026-11-13', catchup_skipped: true })
        await uneCase(null, { day: '2026-11-13', meal: 'dejeuner', catchup_skipped: true })
        await uneCase(null, { day: '2026-11-13', personne: lea })
      }))!
      expect(e.bubble.kind).not.toBe('uncaught_meals')
    })

    it('critère 29 : à 12 h 30, le midi ne compte pas ; à 14 h 59 min 59 s non plus ; à 15 h 00 min 01 s, si', async () => {
      const avec = (instant: string) => semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote(instant)
      }, { instant })
      expect((await avec('2026-11-15T12:30:00+01:00'))!.bubble.kind).not.toBe('uncaught_meals')
      expect((await avec('2026-11-15T14:59:59+01:00'))!.bubble.kind).not.toBe('uncaught_meals')
      const apres = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote('2026-11-15T14:59:59+01:00')
      }, { instant: '2026-11-15T15:00:01+01:00' }))!
      expect(apres.bubble).toEqual({ kind: 'uncaught_meals', count: 1, oldest_day: AUJOURDHUI, newest_day: AUJOURDHUI })
      expect(repas(apres, AUJOURDHUI, 'lunch').passed).toBe(true)
    })

    it('le soir passe à minuit : à 23 h 59, pas encore ; à minuit pile, passé ; à 0 h 05, à rattraper', async () => {
      const avant = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
      }, { instant: '2026-11-15T23:59:00+01:00' }))!
      expect(avant.bubble.kind).not.toBe('uncaught_meals')
      expect(repas(avant, AUJOURDHUI).passed).toBe(false)
      expect(repas((await semaine(undefined, { instant: '2026-11-16T00:00:00+01:00' }))!, AUJOURDHUI).passed).toBe(true)
      const apres = (await semaine(async () => {
        await reponduAuPlacement()
        await toutEstNote()
      }, { instant: '2026-11-16T00:05:00+01:00' }))!
      expect(apres.bubble).toMatchObject({ kind: 'uncaught_meals', count: 1, newest_day: AUJOURDHUI })
    })

    it('arrivée aujourd’hui à 16 h : ni les 7 jours d’avant ni le midi déjà fini ne sont à noter', async () => {
      const e = (await semaine(async () => {
        await reponduAuPlacement()
        await c.query(`update public.user_profile set created_at = '2026-11-15T16:00:00+01:00' where id = $1`,
          [sam.userId])
      }))!
      expect(e.bubble.kind).not.toBe('uncaught_meals')
      expect(e.days.flatMap((d: Etat) => d.meals.map((m: Etat) => caseDe(e, d.day, m.meal).needs_noting)))
        .not.toContain(true)
      expect(caseDe(e, AUJOURDHUI, 'lunch')).toMatchObject({ state: 'nothing_planned', needs_noting: false })
      expect(repas(e, AUJOURDHUI, 'lunch').passed).toBe(true)
    })
  })

  describe('3 · une part du frigo ne sera pas mangée à temps', () => {
    it('le plat le plus pressé, ses parts libres, sa date, « Congèle-les » permis', async () => {
      let plat = ''
      const e = (await semaine(async () => {
        await semaineCalme()
        const recette = await uneRecette(true)
        plat = (await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-17', recette })).dish_id
        await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-17', recette })
        await unePart({ label: 'Chili', due_on: '2026-11-18', cooked_on: '2026-11-15' })
      }))!
      expect(e.bubble).toEqual({ kind: 'unplaced_portions', dish_id: plat, dish_short_name: 'Gratin dauphinois', count: 2,
        due_on: '2026-11-17', freezable: 'yes' })
    })

    it('à date égale, le plat qui a le plus de parts', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        await unePart({ label: 'Chili', due_on: '2026-11-17' })
        await unePart({ label: 'Gratin', due_on: '2026-11-17' })
        await unePart({ label: 'Gratin', due_on: '2026-11-17' })
      }))!
      expect(e.bubble).toMatchObject({ dish_short_name: 'Gratin', count: 2 })
    })

    it('une part réservée, congelée, à jeter, mangée ou jetée n’entre pas', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        await unePart({ location: 'congelateur', due_on: '2026-11-17' })
        await unePart({ due_on: AUJOURDHUI })
        await unePart({ due_on: '2026-11-17', state: 'mangee' })
        await unePart({ due_on: '2026-11-17', state: 'jetee' })
      }))!
      expect(e.bubble.kind).toBe('all_set')
    })

    it('la borne de l’horizon (samedi 21) : un dernier jour vendredi entre, samedi non', async () => {
      const dernierJour = async (due_on: string) => (await semaine(async () => {
        await semaineCalme()
        await unePart({ due_on })
      }))!.bubble.kind
      expect(await dernierJour('2026-11-21')).toBe('unplaced_portions')
      expect(await dernierJour('2026-11-22')).toBe('all_set')
    })

    it('« Congeler » : à vérifier sans recette ; non si la recette ne se congèle pas, si trop tard, ou si sortie', async () => {
      const congelable = async (part: Part, recetteSeCongele?: boolean) => (await semaine(async () => {
        await semaineCalme()
        await unePart({ ...part, recette: recetteSeCongele === undefined ? null : await uneRecette(recetteSeCongele) })
      }))!.bubble.freezable
      expect(await congelable({ due_on: '2026-11-17' })).toBe('check')
      expect(await congelable({ due_on: '2026-11-17' }, false)).toBe('no')
      expect(await congelable({ due_on: '2026-11-17', cooked_on: '2026-11-12' }, true)).toBe('no')
      expect(await congelable({ due_on: '2026-11-17', state: 'decongelee' }, true)).toBe('no')
    })

    it('une part libre que la règle 2 a libérée (repas d’avant-hier pas noté) compte', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        await c.query(`delete from public.meal_slot where user_profile_id = $1 and day = '2026-11-13' and meal = 'diner'`,
          [sam.userId])
        await uneCase((await unePart({ due_on: '2026-11-17' })).id, { day: '2026-11-13' })
      }))!
      expect(e.bubble).toMatchObject({ kind: 'unplaced_portions', count: 1 })
    })
  })

  describe('2 · des parts neuves', () => {
    it('les parts vivantes, non à jeter, créées après la dernière réponse au placement', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T13:00:00Z' })
        await unePart({ location: 'congelateur', due_on: '2027-02-13', created_at: '2026-11-15T14:00:00Z' })
        await unePart({ due_on: AUJOURDHUI, created_at: '2026-11-15T15:00:00Z' })
        await unePart({ due_on: '2026-11-19', state: 'mangee', created_at: '2026-11-15T15:00:00Z' })
        await unePart({ due_on: '2026-11-19', created_at: '2026-11-15T12:00:00Z' })
      }))!
      expect(e.bubble).toEqual({ kind: 'fresh_portions', count: 2 })
      expect(e.fresh.count).toBe(2)
      expect(new Date(e.fresh.cursor).toISOString()).toBe('2026-11-15T14:00:00.000Z')
    })

    it('un foyer qui n’a jamais répondu : toutes ses parts vivantes sont neuves', async () => {
      const e = (await semaine(async () => {
        await toutEstNote()
        await unePart({ due_on: '2026-11-19', created_at: '2020-01-01T00:00:00Z' })
      }))!
      expect(e.bubble).toEqual({ kind: 'fresh_portions', count: 1 })
    })

    it('placée à la main, une part neuve ne l’est plus : la bulle se tait quand toutes sont placées', async () => {
      const uneSurDeux = (await semaine(async () => {
        await semaineCalme()
        const placee = await unePart({ due_on: '2026-11-20', created_at: '2026-11-15T13:00:00Z' })
        await unePart({ due_on: '2026-11-20', created_at: '2026-11-15T14:00:00Z' })
        await uneCase(placee.id, { day: '2026-11-18' })
      }))!
      expect(uneSurDeux.bubble).toEqual({ kind: 'fresh_portions', count: 1 })
      expect(new Date(uneSurDeux.fresh.cursor).toISOString()).toBe('2026-11-15T14:00:00.000Z')

      const toutes = (await semaine(async () => {
        await semaineCalme()
        await uneCase((await unePart({ due_on: '2026-11-20', created_at: '2026-11-15T13:00:00Z' })).id,
          { day: '2026-11-18' })
        await uneCase((await unePart({ due_on: '2026-11-20', created_at: '2026-11-15T14:00:00Z' })).id,
          { day: '2026-11-19' })
      }))!
      expect(toutes.bubble.kind).not.toBe('fresh_portions')
      expect(toutes.fresh).toEqual({ count: 0, cursor: null })
    })

    it('rien de neuf : `fresh` dit zéro, sans curseur', async () => {
      const e = (await semaine(async () => { await semaineCalme() }))!
      expect(e.fresh).toEqual({ count: 0, cursor: null })
    })
  })

  describe('1 · l’autre a mangé ma part', () => {
    it('« Léa a mangé ta part » : son prénom, le plat, le repas perdu, l’avis, une part du même plat', async () => {
      let avis = ''
      let remplacante: { id: string, dish_id: string, version: number }
      const e = (await semaine(async () => {
        await semaineCalme()
        const mangee = await partPrise('Gratin aux courgettes')
        await unePart({ label: 'Chili', due_on: '2026-11-17', created_at: '2026-11-15T12:00:00Z' })
        remplacante = await unePart({ label: 'Gratin aux courgettes', due_on: '2026-11-18',
          created_at: '2026-11-15T12:00:00Z' })
        avis = await unAvis(mangee.dish_id)
      }))!
      expect(e.bubble).toEqual({ kind: 'part_taken', taker_first_name: 'Léa', dish_short_name: 'Gratin aux courgettes',
        lost_meals: [{ day: DEMAIN, meal: 'dinner' }], ids: [avis],
        replacement: { dish_id: remplacante!.dish_id, short_name: 'Gratin aux courgettes', portion_id: remplacante!.id,
          portion_version: remplacante!.version } })
    })

    it('sans part du même plat : le premier plat libre, le plus pressé du frigo ; sans rien de libre : pas d’offre',
      async () => {
        let chili = ''
        const avec = (await semaine(async () => {
          await semaineCalme()
          const mangee = await partPrise('Gratin')
          await unePart({ label: 'Curry', location: 'congelateur', due_on: '2026-11-17' })
          await unePart({ label: 'Hachis', due_on: '2026-11-19' })
          chili = (await unePart({ label: 'Chili', due_on: '2026-11-18' })).id
          await unAvis(mangee.dish_id)
        }))!
        expect(avec.bubble.replacement.portion_id).toBe(chili)
        const sans = (await semaine(async () => {
          await semaineCalme()
          await unAvis((await partPrise('Gratin')).dish_id)
        }))!
        expect(sans.bubble).toMatchObject({ kind: 'part_taken', replacement: null })
      })

    it('l’offre ne prend ni une part réservée ailleurs, ni une part qui ne tiendra pas jusqu’au repas perdu', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        const mangee = await unePart({ label: 'Gratin', due_on: '2026-11-20', state: 'mangee' })
        await unePart({ label: 'Gratin', due_on: '2026-11-18' })
        await uneCase((await unePart({ label: 'Gratin', due_on: '2026-11-20' })).id, { day: '2026-11-18' })
        await unAvis(mangee.dish_id, { day: '2026-11-18', meal: 'dejeuner' })
      }))!
      expect(e.bubble).toMatchObject({ kind: 'part_taken', lost_meals: [{ day: '2026-11-18', meal: 'lunch' }],
        replacement: null })
    })

    it('plusieurs avis : ensemble, du plus ancien repas au plus récent ; le prénom et le plat du dernier', async () => {
      let avisChili = ''
      let avisGratin = ''
      const e = (await semaine(async () => {
        await semaineCalme()
        const gratin = await partPrise('Gratin')
        const chili = await partPrise('Chili', '2026-11-17')
        avisChili = await unAvis(chili.dish_id, { day: '2026-11-17', created_at: '2026-11-15T13:00:00Z' })
        avisGratin = await unAvis(gratin.dish_id, { created_at: '2026-11-15T14:00:00Z' })
      }))!
      expect(e.bubble).toMatchObject({ kind: 'part_taken', dish_short_name: 'Gratin',
        lost_meals: [{ day: DEMAIN, meal: 'dinner' }, { day: '2026-11-17', meal: 'dinner' }],
        ids: [avisGratin, avisChili] })
    })

    it('« Je regarde » (lu) ou le repas rempli l’éteignent ; un avis pour Léa n’est pas pour moi', async () => {
      const kind = async (prepare: (dish: string) => Promise<void>) => (await semaine(async () => {
        await semaineCalme()
        const mangee = await partPrise('Gratin')
        await prepare(mangee.dish_id)
      }))!.bubble.kind
      expect(await kind(async dish => { await unAvis(dish, { read_at: '2026-11-15T14:00:00Z' }) })).not.toBe('part_taken')
      expect(await kind(async dish => {
        await unAvis(dish)
        await unExtra(await uneCase(null, { day: DEMAIN }), 'Resto', true)
      })).not.toBe('part_taken')
      expect(await kind(async dish => { await unAvis(dish, { owner: lea, taken_by: sam.userId }) })).not.toBe('part_taken')
    })

    it('un plat aux parts renommées : le nom de sa première part', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        const mangee = await partPrise('Gratin aux courgettes')
        await unePart({ label: 'Gratin du dimanche', due_on: '2026-11-18', state: 'mangee',
          created_at: '2026-11-15T10:00:00Z', plat: mangee.dish_id })
        await unAvis(mangee.dish_id)
      }))!
      expect(e.bubble).toMatchObject({ kind: 'part_taken', dish_short_name: 'Gratin aux courgettes' })
    })

    it('celui qui a mangé a quitté le foyer : pas de prénom', async () => {
      const e = (await semaine(async () => {
        await semaineCalme()
        const mangee = await partPrise('Gratin')
        await unAvis(mangee.dish_id, { taken_by: voisin.userId })
      }))!
      expect(e.bubble).toMatchObject({ kind: 'part_taken', taker_first_name: null })
    })
  })

  it('les priorités : 1 avant 2, 2 avant 3, 3 avant 4, 4 avant 5', async () => {
    const kind = async (n: number) => (await semaine(async () => {
      await reponduAuPlacement()
      if (n === 5) await toutEstNote()
      if (n <= 3) await unePart({ label: 'Gratin', due_on: '2026-11-17' })
      if (n <= 2) await unePart({ label: 'Chili', due_on: '2026-11-19', created_at: '2026-11-15T13:00:00Z' })
      if (n <= 1) await unAvis((await unePart({ label: 'Hachis', due_on: '2026-11-18', state: 'mangee' })).dish_id)
    }))!.bubble.kind
    expect(await kind(1)).toBe('part_taken')
    expect(await kind(2)).toBe('fresh_portions')
    expect(await kind(3)).toBe('unplaced_portions')
    expect(await kind(4)).toBe('uncaught_meals')
    expect(await kind(5)).toBe('empty_meal_ahead')
  })
})

describe('les jours de 23 h et de 25 h', () => {
  it('le 28 mars 2027 (23 h) : le midi passe à 15 h de Paris, soit 13 h UTC', async () => {
    const avant = (await semaine(undefined, { instant: '2027-03-28T12:59:59Z' }))!
    const apres = (await semaine(undefined, { instant: '2027-03-28T13:00:01Z' }))!
    expect(avant.today).toBe('2027-03-28')
    expect(repas(avant, '2027-03-28', 'lunch').passed).toBe(false)
    expect(repas(apres, '2027-03-28', 'lunch').passed).toBe(true)
  })

  it('le 25 octobre 2026 (25 h) : le soir passe à minuit de Paris, soit 23 h UTC', async () => {
    const avant = (await semaine(undefined, { instant: '2026-10-25T22:59:59Z' }))!
    const apres = (await semaine(undefined, { instant: '2026-10-25T23:00:01Z' }))!
    expect(avant.today).toBe('2026-10-25')
    expect(repas(avant, '2026-10-25').passed).toBe(false)
    expect(apres.today).toBe('2026-10-26')
    expect(repas(apres, '2026-10-25').passed).toBe(true)
  })
})
