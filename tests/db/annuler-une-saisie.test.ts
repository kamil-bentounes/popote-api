/**
 * Annuler une saisie précise (parcours « Aujourd'hui », A8) : `public.annule_une_saisie`.
 *
 * Les saisies sont écrites par `public.note_un_repas`, comme le client les écrit ; l'annulation est appelée de même :
 * rôle `authenticated`, `auth.uid()` posé, l'horloge de la base (`popote.maintenant`) réglée au mercredi 10 mars 2027
 * à 19 h 30 (Paris = UTC+1). Chaque appel est validé, sauf dans les cas de course, qui tiennent deux transactions
 * ouvertes. Chaque cas a son foyer (Sam et Léa). Ce fichier ne remet jamais la base à zéro.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import pg from 'pg'
import { randomUUID } from 'node:crypto'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

const db = admin()
let proprietaire: pg.Client
let seconde: pg.Client

beforeAll(async () => {
  proprietaire = await connexion()
  seconde = await connexion()
})
afterAll(async () => {
  await proprietaire.end()
  await seconde.end()
})

const AUJOURDHUI = '2027-03-10'
const DEMAIN = '2027-03-11'
const SOIR = '2027-03-10T19:30:00+01:00'
const LASAGNES = 'Lasagnes aux légumes'
const CHILI = 'Chili con carne'

type Foyer = { sam: Actor; lea: Actor }

async function foyer(nom: string): Promise<Foyer> {
  const sam = await makeActor(`${nom}-sam`)
  const lea = await makeActor(`${nom}-lea`)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
  return { sam, lea }
}

async function part(membre: Actor, label = LASAGNES) {
  const { data, error } = await db.from('portion').insert({
    household_id: membre.householdId, label, grams: 340, kcal: 480, protein_g: 31, fiber_g: 5, carb_g: 40, fat_g: 15,
    location: 'frigo', state: 'au_frais',
    // Cuite la veille du jour du test : bonne à manger ce jour-là (A-1 refuse une part à jeter).
    cooked_on: '2027-03-09',
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function repas(membre: Actor, state: 'prevu' | 'mange' | 'saute', portionId: string | null) {
  const { data, error } = await db.from('meal_slot').insert({
    household_id: membre.householdId, user_profile_id: membre.userId, day: AUJOURDHUI, meal: 'diner', state,
    portion_id: portionId, eaten_at: state === 'mange' ? new Date().toISOString() : null,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

/** Ouvre une transaction comme le client et pose l'horloge de la base ; la transaction reste ouverte. */
async function commeLeClient(c: pg.Client, appelant: { userId: string }, now = SOIR) {
  await c.query('begin')
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: appelant.userId, role: 'authenticated' }), now])
  await c.query('set local role authenticated')
}

async function valide<T>(c: pg.Client, travail: () => Promise<T>): Promise<T> {
  try {
    const r = await travail()
    await c.query('commit')
    return r
  } catch (e) {
    await c.query('rollback')
    throw e
  }
}

/** Une saisie écrite par `note_un_repas`, comme le client l'écrit ; rend son identifiant. */
async function note(appelant: { userId: string }, items: unknown[], now = SOIR): Promise<string> {
  const id = randomUUID()
  const r = await valide(proprietaire, async () => {
    await commeLeClient(proprietaire, appelant, now)
    const { rows } = await proprietaire.query(
      `select public.note_un_repas($1, $2, 'diner', $2, 'diner', null, $3) as r`,
      [id, AUJOURDHUI, JSON.stringify(items)])
    return rows[0].r
  })
  expect(r).toMatchObject({ status: 'ok', entry: { id } })
  return id
}

const mange = (portionId: string) => [{ type: 'planned_dish', portion_id: portionId }]
const duStock = (label = CHILI) =>
  [{ type: 'stock_dish', dish: { recipe_id: null, label, location: 'frigo', state: 'au_frais' } }]
const libre = (label = 'Yaourt', kcal = 80) =>
  ({ type: 'free', label, kcal, protein_g: 4, grams: null, estimated: false })

type Morceau = {
  meal_row: { state: string; dish: { portion_id: string | null } | null; last_entry: { id: string } | null }
  journey: { energy: { value: number } }
  streak: { days: number; counts_today: boolean }
  worlds: { fridge: { portions: number } }
}
type Resultat = {
  status: string
  replay?: boolean
  entry?: { id: string; version: number; kind: string; day: string; meal: string; cancelled: boolean }
  restored_planned?: boolean
  lost_meals?: { day: string; meal: string; person_id: string; reason: string }[]
  today?: Morceau
}

type Annulation = { version?: number; todayDay?: string | null; todayMeal?: string; now?: string }

/** Appelle l'annulation dans une transaction ouverte comme le client ; la transaction reste ouverte. */
async function appelle(c: pg.Client, appelant: { userId: string }, entry: string, a: Annulation = {}) {
  await commeLeClient(c, appelant, a.now)
  const { rows } = await c.query('select public.annule_une_saisie($1, $2, $3, $4) as r',
    [entry, a.version ?? 1, a.todayDay === undefined ? AUJOURDHUI : a.todayDay, a.todayMeal ?? 'diner'])
  return rows[0].r as Resultat
}

/** Une annulation validée. */
const annule = (appelant: { userId: string }, entry: string, a: Annulation = {}) =>
  valide(proprietaire, () => appelle(proprietaire, appelant, entry, a))

async function saisie(id: string) {
  const { rows } = await proprietaire.query(
    `select version, cancelled_at is not null as annulee, restored_planned from public.meal_entry where id = $1`, [id])
  return rows[0]
}

async function caseDe(slotId: string) {
  const { rows } = await proprietaire.query(
    'select state, portion_id, eaten_at from public.meal_slot where id = $1', [slotId])
  return rows[0]
}

async function etatDe(portionId: string) {
  const { rows } = await proprietaire.query('select state from public.portion where id = $1', [portionId])
  return rows[0].state as string
}

async function extrasDe(slotId: string) {
  const { rows } = await proprietaire.query(
    'select label, planifie from public.meal_extra where meal_slot_id = $1 order by label', [slotId])
  return rows
}

/** Le dîner de demain du membre, prévu avec la part. */
async function caseDeDemain(membre: Actor, portionId: string) {
  const { data, error } = await db.from('meal_slot').insert({
    household_id: membre.householdId, user_profile_id: membre.userId, day: DEMAIN, meal: 'diner', state: 'prevu',
    portion_id: portionId,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

/** Les avis « on a pris ta part » laissés au membre (D21). */
async function avisDe(membre: Actor) {
  const { rows } = await proprietaire.query(
    'select id from public.portion_taken_notice where owner_id = $1', [membre.userId])
  return rows
}

async function casesDe(membre: Actor) {
  const { rows } = await proprietaire.query(
    'select state, portion_id from public.meal_slot where user_profile_id = $1', [membre.userId])
  return rows
}

describe('annuler « Mangé » : tout revient comme avant', () => {
  it('la part retourne au frigo, la case redevient prévue, la jauge et la série reculent', async () => {
    const { sam } = await foyer('annule-mange')
    const lasagnes = await part(sam)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))

    const r = await annule(sam, id)

    expect(r).toMatchObject({
      status: 'ok', replay: false, restored_planned: true,
      entry: { id, version: 2, kind: 'meal', day: AUJOURDHUI, meal: 'dinner', cancelled: true },
    })
    expect(r.today!.meal_row).toMatchObject({ state: 'planned', dish: { portion_id: lasagnes }, last_entry: null })
    expect(r.today!.journey.energy.value).toBe(0)
    expect(r.today!.streak).toEqual({ days: 0, counts_today: false })
    expect(r.today!.worlds.fridge.portions).toBe(1)
    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: lasagnes, eaten_at: null })
    expect(await etatDe(lasagnes)).toBe('au_frais')
    expect(await saisie(id)).toEqual({ version: 2, annulee: true, restored_planned: true })
  })

  it('un plat du stock à la place du plat prévu : le chili retourne au stock, les lasagnes reviennent', async () => {
    const { sam } = await foyer('annule-stock')
    const lasagnes = await part(sam)
    const chili = await part(sam, CHILI)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, duStock())
    expect(await caseDe(soir)).toMatchObject({ state: 'mange', portion_id: chili })

    const r = await annule(sam, id)

    expect(r).toMatchObject({ status: 'ok', restored_planned: true })
    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: lasagnes, eaten_at: null })
    expect([await etatDe(lasagnes), await etatDe(chili)]).toEqual(['au_frais', 'au_frais'])
  })

  it('un plat du stock qui avait pris la part du dîner de Léa demain : elle le reprend, son avis s’efface ; '
    + 'rejouée, la même réponse', async () => {
    const { sam, lea } = await foyer('annule-stock-prise')
    const chili = await part(sam, CHILI)
    const demain = await caseDeDemain(lea, chili)
    const id = await note(sam, duStock())
    expect(await caseDe(demain)).toMatchObject({ state: 'prevu', portion_id: null })
    expect(await avisDe(lea)).toHaveLength(1)

    const r = await annule(sam, id)

    expect(r).toMatchObject({ status: 'ok', lost_meals: [] })
    expect(await etatDe(chili)).toBe('au_frais')
    expect(await caseDe(demain)).toMatchObject({ state: 'prevu', portion_id: chili })
    expect(await avisDe(lea)).toEqual([])
    expect(await annule(sam, id)).toEqual({ ...r, replay: true })
  })

  it('le dîner de Léa a pris un autre plat depuis : il est dans lost_meals, la part revient libre et l’avis reste',
    async () => {
      const { sam, lea } = await foyer('annule-stock-reprise')
      const chili = await part(sam, CHILI)
      const lasagnes = await part(sam)
      const demain = await caseDeDemain(lea, chili)
      const id = await note(sam, duStock())
      await proprietaire.query('update public.meal_slot set portion_id = $2 where id = $1', [demain, lasagnes])

      const r = await annule(sam, id)

      expect(r).toMatchObject({ status: 'ok', lost_meals: [{ day: DEMAIN, meal: 'dinner', person_id: lea.userId, reason: 'taken' }] })
      expect(await etatDe(chili)).toBe('au_frais')
      expect(await caseDe(demain)).toMatchObject({ state: 'prevu', portion_id: lasagnes })
      expect(await avisDe(lea)).toHaveLength(1)
    })

  it('« autre chose » à la place du plat prévu : ses extras partent, le plat prévu revient', async () => {
    const { sam } = await foyer('annule-autre')
    const lasagnes = await part(sam)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, [libre('Kebab-frites', 950)])

    const r = await annule(sam, id)

    expect(r).toMatchObject({ status: 'ok', restored_planned: true })
    expect(r.today!.meal_row).toMatchObject({ state: 'planned', dish: { portion_id: lasagnes } })
    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: lasagnes, eaten_at: null })
    expect(await extrasDe(soir)).toEqual([])
    expect(await etatDe(lasagnes)).toBe('au_frais')
  })

  it.each([
    ['mangées par Léa', async (f: Foyer, lasagnes: string) => {
      await note(f.lea, duStock(LASAGNES))
      expect(await etatDe(lasagnes)).toBe('mangee')
    }],
    ['jetées', async (_f: Foyer, lasagnes: string) => {
      await proprietaire.query(`update public.portion set state = 'jetee' where id = $1`, [lasagnes])
    }],
    ['réclamées par la case prévue de Léa', async (f: Foyer, lasagnes: string) => {
      await repas(f.lea, 'prevu', lasagnes)
    }],
    ['supprimées', async (_f: Foyer, lasagnes: string) => {
      await proprietaire.query('delete from public.portion where id = $1', [lasagnes])
    }],
  ])('les lasagnes libérées ont été %s entre-temps : l’annulation réussit, la case revient sans plat', async (
    _cas, entreTemps) => {
    const f = await foyer('annule-libere')
    const lasagnes = await part(f.sam)
    const chili = await part(f.sam, CHILI)
    const soir = await repas(f.sam, 'prevu', lasagnes)
    const id = await note(f.sam, duStock())
    await entreTemps(f, lasagnes)
    const avant = await proprietaire.query(
      'select id, state, portion_id from public.meal_slot where user_profile_id = $1', [f.lea.userId])

    const r = await annule(f.sam, id)

    expect(r).toMatchObject({ status: 'ok', restored_planned: false, entry: { id, version: 2, cancelled: true } })
    expect(r.today!.meal_row).toMatchObject({ state: 'nothing_planned', dish: null })
    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: null, eaten_at: null })
    expect(await etatDe(chili)).toBe('au_frais')
    expect((await proprietaire.query(
      'select id, state, portion_id from public.meal_slot where user_profile_id = $1', [f.lea.userId])).rows)
      .toEqual(avant.rows)
  })

  it('la case que la saisie a créée s’en va, vide ; sans plat prévu avant, aucun ne revient', async () => {
    const { sam } = await foyer('annule-creee')
    const chili = await part(sam, CHILI)
    const id = await note(sam, [...duStock(), libre()])

    const r = await annule(sam, id)

    expect(r).toMatchObject({ status: 'ok', restored_planned: false })
    expect(r.today!.meal_row).toMatchObject({ state: 'nothing_planned' })
    expect(await casesDe(sam)).toEqual([])
    expect(await etatDe(chili)).toBe('au_frais')
  })

  it('la case que la saisie a créée reste si l’ancienne appli y a ajouté un extra depuis', async () => {
    const { sam } = await foyer('annule-creee-extra')
    const id = await note(sam, [libre()])
    const [{ id: soir }] = (await proprietaire.query(
      'select id from public.meal_slot where user_profile_id = $1', [sam.userId])).rows
    expect((await db.from('meal_extra').insert({
      household_id: sam.householdId, meal_slot_id: soir, label: 'Pomme', kcal: 50, protein_g: 0,
    })).error).toBeNull()

    expect(await annule(sam, id)).toMatchObject({ status: 'ok' })

    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: null, eaten_at: null })
    // « Autre chose » défait comme par l'ancienne appli : l'extra qui reste ne compte plus tant que rien n'est mangé.
    expect(await extrasDe(soir)).toEqual([{ label: 'Pomme', planifie: true }])
  })

  it('un repas sauté puis noté redevient sauté', async () => {
    const { sam } = await foyer('annule-saute')
    const soir = await repas(sam, 'saute', null)
    const id = await note(sam, [libre()])

    expect(await annule(sam, id)).toMatchObject({ status: 'ok', restored_planned: false })

    expect(await caseDe(soir)).toEqual({ state: 'saute', portion_id: null, eaten_at: null })
  })
})

describe('annuler un ajout : ses extras seulement', () => {
  it('après un dessert, le repas ne s’annule pas ; le dessert, si ; puis le repas', async () => {
    const { sam } = await foyer('annule-dessert')
    const lasagnes = await part(sam)
    const soir = await repas(sam, 'prevu', lasagnes)
    const plat = await note(sam, mange(lasagnes))
    const dessert = await note(sam, [libre('Yaourt'), libre('Carré de chocolat', 55)])
    expect(await extrasDe(soir)).toHaveLength(2)

    const refus = await annule(sam, plat)
    expect(refus).toMatchObject({ status: 'saisie_non_derniere' })
    expect(refus.today!.meal_row).toMatchObject({ state: 'eaten', last_entry: { id: dessert } })
    expect(await saisie(plat)).toEqual({ version: 1, annulee: false, restored_planned: null })
    expect(await caseDe(soir)).toMatchObject({ state: 'mange', portion_id: lasagnes })

    const r = await annule(sam, dessert)
    expect(r).toMatchObject({
      status: 'ok', restored_planned: true, entry: { id: dessert, version: 2, kind: 'addition', cancelled: true },
    })
    expect(r.today!.meal_row).toMatchObject({ state: 'eaten', last_entry: { id: plat } })
    expect(r.today!.journey.energy.value).toBe(480)
    expect(await extrasDe(soir)).toEqual([])
    expect(await caseDe(soir)).toMatchObject({ state: 'mange', portion_id: lasagnes })
    expect(await etatDe(lasagnes)).toBe('mangee')

    expect(await annule(sam, plat)).toMatchObject({ status: 'ok', entry: { id: plat, cancelled: true } })
    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: lasagnes, eaten_at: null })
  })

  it('ne retire que ses extras : ceux de l’ancienne appli restent', async () => {
    const { sam } = await foyer('annule-ajout-seul')
    const soir = await repas(sam, 'mange', null)
    expect((await db.from('meal_extra').insert({
      household_id: sam.householdId, meal_slot_id: soir, label: 'Pomme', kcal: 50, protein_g: 0,
    })).error).toBeNull()
    const id = await note(sam, [libre()])

    expect(await annule(sam, id)).toMatchObject({ status: 'ok', entry: { kind: 'addition' } })

    expect(await extrasDe(soir)).toEqual([{ label: 'Pomme', planifie: false }])
    expect(await caseDe(soir)).toMatchObject({ state: 'mange' })
  })

  it('un extra que l’ancienne appli a déplacé sur une autre case n’est plus le sien : il reste', async () => {
    const { sam } = await foyer('annule-deplace')
    const soir = await repas(sam, 'mange', null)
    const id = await note(sam, [libre()])
    const { data: midi, error } = await db.from('meal_slot').insert({
      household_id: sam.householdId, user_profile_id: sam.userId, day: AUJOURDHUI, meal: 'dejeuner', state: 'prevu',
    }).select().single()
    expect(error).toBeNull()
    await proprietaire.query('update public.meal_extra set meal_slot_id = $2 where meal_slot_id = $1', [soir, midi!.id])

    expect(await annule(sam, id)).toMatchObject({ status: 'ok' })

    expect(await extrasDe(midi!.id)).toEqual([{ label: 'Yaourt', planifie: false }])
  })
})

describe('les refus', () => {
  it('une version périmée : saisie_perimee avec le morceau, rien ne bouge', async () => {
    const { sam } = await foyer('annule-perimee')
    const lasagnes = await part(sam)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))

    for (const version of [0, 2]) {
      const r = await annule(sam, id, { version })
      expect(r).toMatchObject({ status: 'saisie_perimee', today: { meal_row: { state: 'eaten', last_entry: { id } } } })
    }
    expect(await saisie(id)).toEqual({ version: 1, annulee: false, restored_planned: null })
    expect(await caseDe(soir)).toMatchObject({ state: 'mange', portion_id: lasagnes })
    expect(await etatDe(lasagnes)).toBe('mangee')

    await annule(sam, id)
    expect(await annule(sam, id, { version: 2 })).toMatchObject({ status: 'saisie_perimee' })
  })

  // La saisie de Léa, Sam l'annule (A-2) : `noter-pour-l-autre.test.ts`.
  it('une saisie inconnue ou une pierre tombale : saisie_introuvable, la même réponse', async () => {
    const { sam } = await foyer('annule-introuvable')
    // Le repas de Sam est déjà noté par l'ancienne appli : « Mangé » n'écrit rien, sa saisie est une pierre tombale.
    const chili = await part(sam, CHILI)
    const soir = await repas(sam, 'mange', chili)
    const tombe = randomUUID()
    await valide(proprietaire, async () => {
      await commeLeClient(proprietaire, sam)
      await proprietaire.query(`select public.note_un_repas($1, $2, 'diner', $2, 'diner', null, $3)`,
        [tombe, AUJOURDHUI, JSON.stringify(mange(chili))])
    })
    expect((await proprietaire.query('select tombstone from public.meal_entry where id = $1', [tombe])).rows)
      .toEqual([{ tombstone: true }])

    for (const [entry, version] of [[randomUUID(), 1], [tombe, 1], [tombe, 2]] as const) {
      expect(await annule(sam, entry, { version })).toEqual({ status: 'saisie_introuvable' })
    }
    expect(await caseDe(soir)).toMatchObject({ state: 'mange', portion_id: chili })
  })

  it('une saisie d’un autre foyer, même la sienne d’avant : saisie_introuvable', async () => {
    // Créé d'abord : le responsable d'un foyer en est le plus ancien membre, Sam y arrive après lui.
    const ailleurs = await makeActor('annule-nouveau-foyer')
    const { sam } = await foyer('annule-ancien-foyer')
    const lasagnes = await part(sam)
    await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))
    expect((await db.from('user_profile').update({ household_id: ailleurs.householdId }).eq('id', sam.userId)).error)
      .toBeNull()

    expect(await annule(sam, id)).toEqual({ status: 'saisie_introuvable' })
    expect(await etatDe(lasagnes)).toBe('mangee')
  })

  it.each([
    ['jetée', async (_f: Foyer, lasagnes: string) => {
      await proprietaire.query(`update public.portion set state = 'jetee' where id = $1`, [lasagnes])
    }],
    ['portée par la case mangée de Léa', async (f: Foyer, lasagnes: string) => {
      await repas(f.lea, 'mange', lasagnes)
    }],
  ])('la part consommée a été %s : part_plus_disponible, la saisie et la case intactes', async (_cas, entreTemps) => {
    const f = await foyer('annule-reprise')
    const lasagnes = await part(f.sam)
    const soir = await repas(f.sam, 'prevu', lasagnes)
    const id = await note(f.sam, mange(lasagnes))
    await entreTemps(f, lasagnes)
    const avant = await caseDe(soir)
    const etat = await etatDe(lasagnes)

    const r = await annule(f.sam, id)

    expect(r).toMatchObject({ status: 'part_plus_disponible', today: { meal_row: { state: 'eaten' } } })
    expect(await saisie(id)).toEqual({ version: 1, annulee: false, restored_planned: null })
    expect(await caseDe(soir)).toEqual(avant)
    expect(await etatDe(lasagnes)).toBe(etat)
  })

  it('une saisie de plus de 7 jours : cible_impossible, sans morceau ; à 7 jours, elle s’annule', async () => {
    const { sam } = await foyer('annule-vieille')
    const lasagnes = await part(sam)
    await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))

    expect(await annule(sam, id, { now: '2027-03-18T12:00:00+01:00', todayDay: '2027-03-18', todayMeal: 'dejeuner' }))
      .toEqual({ status: 'cible_impossible' })
    expect(await saisie(id)).toMatchObject({ annulee: false })
    expect(await annule(sam, id, { now: '2027-03-17T23:30:00+01:00', todayDay: '2027-03-17' }))
      .toMatchObject({ status: 'ok' })
  })

  it('sans foyer : aucun_foyer ; un moment de l’écran invalide : une erreur', async () => {
    const orphelin = await makeOrphan()
    expect(await annule(orphelin, randomUUID())).toEqual({ status: 'aucun_foyer' })

    const { sam } = await foyer('annule-moment')
    await expect(annule(sam, randomUUID(), { todayMeal: 'gouter' })).rejects.toMatchObject({ code: '22023' })
    await expect(annule(sam, randomUUID(), { todayDay: null })).rejects
      .toMatchObject({ code: '22023' })
  })
})

describe('le rejeu et l’ancienne appli', () => {
  it('deux appareils : la seconde annulation rend la même réponse, sans effet', async () => {
    const { sam, lea } = await foyer('annule-deux')
    const lasagnes = await part(sam)
    const chili = await part(sam, CHILI)
    await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, duStock())
    await note(lea, duStock(LASAGNES))

    const premiere = await annule(sam, id)
    const rejeu = await annule(sam, id)

    expect(premiere).toMatchObject({ status: 'ok', replay: false, restored_planned: false })
    expect(rejeu).toEqual({ ...premiere, replay: true })
    expect(await saisie(id)).toEqual({ version: 2, annulee: true, restored_planned: false })
    expect(await etatDe(chili)).toBe('au_frais')
  })

  it('l’ancienne appli a déjà défait le repas : l’annulation ne touche plus la case et libère la note', async () => {
    const { sam } = await foyer('annule-ancienne')
    const lasagnes = await part(sam)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))
    await valide(proprietaire, async () => {
      await commeLui(proprietaire, sam.userId)
      await proprietaire.query('select public.annule_mange($1)', [soir])
    })

    expect(await annule(sam, id)).toMatchObject({ status: 'ok', restored_planned: true })

    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: lasagnes, eaten_at: null })
    expect(await etatDe(lasagnes)).toBe('au_frais')
    await note(sam, mange(lasagnes))
    expect(await etatDe(lasagnes)).toBe('mangee')
  })

  it('l’ancienne appli a remangé un autre plat sur la case : l’annulation ne le défait pas', async () => {
    const { sam } = await foyer('annule-remange')
    const lasagnes = await part(sam)
    const chili = await part(sam, CHILI)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))
    await proprietaire.query(`update public.meal_slot set state = 'prevu', eaten_at = null where id = $1`, [soir])
    await proprietaire.query(`update public.portion set state = 'au_frais' where id = $1`, [lasagnes])
    await proprietaire.query(
      `update public.meal_slot set state = 'mange', eaten_at = now(), portion_id = $2 where id = $1`, [soir, chili])

    expect(await annule(sam, id)).toMatchObject({ status: 'ok', restored_planned: false })

    expect(await caseDe(soir)).toMatchObject({ state: 'mange', portion_id: chili })
    expect([await etatDe(lasagnes), await etatDe(chili)]).toEqual(['au_frais', 'mangee'])
  })
})

describe('les courses', () => {
  it('la même annulation sur deux téléphones en même temps : la seconde attend, puis rejoue', async () => {
    const { sam } = await foyer('annule-course')
    const lasagnes = await part(sam)
    await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, mange(lasagnes))

    const premiere = await appelle(proprietaire, sam, id)
    const deuxieme = suivie(appelle(seconde, sam, id))
    try {
      await attends(300)
      expect(deuxieme.fini).toBe(false)
    } finally {
      await proprietaire.query('commit')
    }
    const r = await deuxieme.p
    await seconde.query('commit')

    expect(premiere).toMatchObject({ status: 'ok', replay: false })
    expect(r).toMatchObject({ status: 'ok', replay: true, entry: { version: 2 } })
    expect(await etatDe(lasagnes)).toBe('au_frais')
  })

  it('Léa mange les lasagnes libérées pendant l’annulation : l’annulation l’attend et ne les réclame pas', async () => {
    const { sam, lea } = await foyer('annule-course-lea')
    const lasagnes = await part(sam)
    await part(sam, CHILI)
    const soir = await repas(sam, 'prevu', lasagnes)
    const id = await note(sam, duStock())

    await commeLeClient(seconde, lea)
    expect((await seconde.query(`select public.note_un_repas($1, $2, 'diner', $2, 'diner', null, $3) as r`,
      [randomUUID(), AUJOURDHUI, JSON.stringify(duStock(LASAGNES))])).rows[0].r).toMatchObject({ status: 'ok' })
    const annulation = suivie(appelle(proprietaire, sam, id))
    try {
      await attends(300)
      expect(annulation.fini).toBe(false)
    } finally {
      await seconde.query('commit')
    }
    const r = await annulation.p
    await proprietaire.query('commit')

    expect(r).toMatchObject({ status: 'ok', restored_planned: false })
    expect(await caseDe(soir)).toEqual({ state: 'prevu', portion_id: null, eaten_at: null })
    expect(await etatDe(lasagnes)).toBe('mangee')
  })

  it('« retirer » un extra sur l’autre téléphone tient la case : l’annulation l’attend, sans interblocage', async () => {
    const { sam } = await foyer('annule-retire')
    const soir = await repas(sam, 'mange', null)
    const id = await note(sam, [libre('Yaourt'), libre('Carré de chocolat', 55)])
    const [{ id: yaourt }] = (await proprietaire.query(
      `select id from public.meal_extra where meal_slot_id = $1 and label = 'Yaourt'`, [soir])).rows

    // L'autre téléphone tient la case, comme `retire_un_extra`, avant de retirer l'extra.
    await commeLui(seconde, sam.userId)
    await seconde.query('select 1 from public.meal_slot where id = $1 for update', [soir])
    const annulation = suivie(appelle(proprietaire, sam, id))
    try {
      await attends(300)
      expect(annulation.fini).toBe(false)
      const { rows } = await seconde.query('select public.retire_un_extra($1) as r', [yaourt])
      expect(rows[0].r).toEqual({ extra: true, case: false })
    } finally {
      await seconde.query('commit')
    }
    const r = await annulation.p
    await proprietaire.query('commit')

    expect(r).toMatchObject({ status: 'ok' })
    expect(await extrasDe(soir)).toEqual([])
  })
})
