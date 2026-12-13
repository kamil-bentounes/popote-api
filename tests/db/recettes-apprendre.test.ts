/**
 * Ce que la migration 0266 doit tenir : le foyer apprend un contenant, le poids d'une pièce et l'aliment d'un mot en
 * une réponse, par trois fonctions qui n'écrivent que pour son foyer ; le poids dit prime sur la pesée sans la toucher.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

let sam: Actor
let lea: Actor
let voisin: Actor
let proprietaire: pg.Client
let creme: string
let yaourt: string
let oignon: string
const unique = () => `${Date.now()}-${Math.random().toString(36).slice(2)}`
const PREFIXE = 'Banc 0266'
const TABLES = ['household_declared_weight', 'household_term_food'] as const

async function nouvelAliment(nom: string) {
  const { rows } = await proprietaire.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, $2) returning id`,
    [`${PREFIXE}-${unique()}`, nom])
  return rows[0].id as string
}

async function appelle(a: { client: Actor['client'] }, fonction: string, args: Record<string, unknown>) {
  const { data, error } = await a.client.rpc(fonction, args)
  expect(error).toBeNull()
  return data
}

const contenant = (a: Actor, food: string, container: string, grams: number | null) =>
  appelle(a, 'cuisiner_apprend_un_contenant', { p_food: food, p_container: container, p_grams: grams })
const piece = (a: Actor, food: string, grams: number | null) =>
  appelle(a, 'cuisiner_dit_le_poids_d_une_piece', { p_food: food, p_grams: grams })
const mot = (a: Actor, term: string | null, food: string) =>
  appelle(a, 'cuisiner_choisit_un_aliment', { p_term: term, p_food: food })

async function poidsDeContenant(foyer: string, food: string, container: string) {
  const { rows } = await proprietaire.query(
    `select grams::float8 as grams from public.household_container_weight
      where household_id = $1 and food_id = $2 and container = $3`, [foyer, food, container])
  return rows[0]?.grams ?? null
}

async function poidsDePiece(food: string, foyer: string) {
  const { rows } = await proprietaire.query('select private.poids_de_piece($1, $2)::float8 as grams', [food, foyer])
  return rows[0].grams
}

beforeAll(async () => {
  sam = await makeActor('sam-recettes-0266')
  lea = await makeActor('lea-recettes-0266')
  voisin = await makeActor('voisin-recettes-0266')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  proprietaire = await connexion()
  creme = await nouvelAliment('Crème de test')
  yaourt = await nouvelAliment('Yaourt de test')
  oignon = await nouvelAliment('Oignon de test')
  expect(await piece(sam, oignon, 110)).toEqual({ status: 'ok' })
  expect(await mot(sam, 'crème', creme)).toEqual({ status: 'ok', term: 'creme' })
  expect(await piece(voisin, oignon, 90)).toEqual({ status: 'ok' })
  expect(await mot(voisin, 'crème', yaourt)).toEqual({ status: 'ok', term: 'creme' })
})

afterAll(async () => {
  const rendre = (quoi: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${quoi} : ${error.message}`)
  }
  for (const a of [sam, lea, voisin])
    rendre(`le compte ${a.email}`, (await admin().auth.admin.deleteUser(a.userId)).error)
  rendre('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, voisin.householdId])).error)
  await proprietaire.query('delete from public.food where id = any($1)', [[creme, yaourt, oignon]])
  await proprietaire.end()
})

describe('un contenant', () => {
  it("se dit une fois, se corrige, et ne change ni un autre aliment ni un autre contenant", async () => {
    expect(await contenant(sam, creme, 'pot', 125)).toEqual({ status: 'ok' })
    expect(await contenant(sam, yaourt, 'pot', 150)).toEqual({ status: 'ok' })
    expect(await contenant(lea, creme, 'pot', 125)).toEqual({ status: 'ok' })
    expect(await poidsDeContenant(sam.householdId, creme, 'pot')).toBe(125)

    expect(await contenant(lea, creme, 'pot', 200)).toEqual({ status: 'ok' })
    expect(await poidsDeContenant(sam.householdId, creme, 'pot')).toBe(200)
    expect(await poidsDeContenant(sam.householdId, yaourt, 'pot')).toBe(150)
    expect(await poidsDeContenant(sam.householdId, creme, 'jar')).toBeNull()
  })

  it("d'un foyer ne touche pas celui du voisin", async () => {
    expect(await contenant(voisin, creme, 'can', 400)).toEqual({ status: 'ok' })
    expect(await contenant(sam, creme, 'can', 250)).toEqual({ status: 'ok' })
    expect(await poidsDeContenant(voisin.householdId, creme, 'can')).toBe(400)
    expect(await poidsDeContenant(sam.householdId, creme, 'can')).toBe(250)
  })

  it.each([
    ['0 g', 'pot', 0],
    ['plus de 5 kg', 'pot', 5000.5],
    ['un poids négatif', 'pot', -1],
    ['un poids nul', 'pot', null],
    ['un contenant inconnu', 'tube', 100],
  ])('refuse %s : parametre_invalide', async (_cas, container, grams) => {
    expect(await contenant(sam, creme, container, grams)).toEqual({ status: 'parametre_invalide' })
  })

  it('accepte 5 kg', async () => {
    expect(await contenant(sam, creme, 'bag', 5000)).toEqual({ status: 'ok' })
    expect(await poidsDeContenant(sam.householdId, creme, 'bag')).toBe(5000)
  })

  it('refuse un aliment hors du référentiel : aliment_introuvable', async () => {
    expect(await contenant(sam, crypto.randomUUID(), 'pot', 100)).toEqual({ status: 'aliment_introuvable' })
  })
})

describe("le poids d'une pièce", () => {
  it('dit une fois suffit : il prime sur la pesée active et sur la référence, sans toucher la pesée', async () => {
    const aliment = await nouvelAliment('Poireau de test')
    try {
      expect(await poidsDePiece(aliment, sam.householdId)).toBeNull()
      await proprietaire.query(
        `insert into public.unit_weight (food_id, label, grams, confidence) values ($1, 'poireau', 200, 0.9)`, [aliment])
      expect(await poidsDePiece(aliment, sam.householdId)).toBe(200)
      await proprietaire.query(
        `insert into public.household_unit_weight (household_id, food_id, unit_label, grams, observations, seuil, actif)
         values ($1, $2, 'poireau', 180, 2, 3, false)`, [sam.householdId, aliment])
      expect(await poidsDePiece(aliment, sam.householdId), 'une pesée inactive ne prime pas').toBe(200)
      await proprietaire.query(
        `update public.household_unit_weight set observations = 3, actif = true where food_id = $1`, [aliment])
      expect(await poidsDePiece(aliment, sam.householdId)).toBe(180)

      expect(await piece(sam, aliment, 150)).toEqual({ status: 'ok' })
      expect(await poidsDePiece(aliment, sam.householdId)).toBe(150)
      expect(await poidsDePiece(aliment, voisin.householdId), 'le voisin garde la référence').toBe(200)
      const { rows } = await proprietaire.query(
        `select grams::float8 as grams, observations, seuil, actif from public.household_unit_weight where food_id = $1`,
        [aliment])
      expect(rows).toEqual([{ grams: 180, observations: 3, seuil: 3, actif: true }])
    } finally {
      await proprietaire.query('delete from public.food where id = $1', [aliment])
    }
  })

  it("se corrige, foyer par foyer", async () => {
    expect(await poidsDePiece(oignon, sam.householdId)).toBe(110)
    expect(await poidsDePiece(oignon, voisin.householdId)).toBe(90)
    expect(await piece(lea, oignon, 120)).toEqual({ status: 'ok' })
    expect(await poidsDePiece(oignon, sam.householdId)).toBe(120)
    expect(await poidsDePiece(oignon, voisin.householdId)).toBe(90)
  })

  it.each([['0 g', 0], ['plus de 5 kg', 5001], ['un poids nul', null]])(
    'refuse %s : parametre_invalide', async (_cas, grams) => {
      expect(await piece(sam, oignon, grams)).toEqual({ status: 'parametre_invalide' })
    })

  it('refuse un aliment hors du référentiel : aliment_introuvable', async () => {
    expect(await piece(sam, crypto.randomUUID(), 100)).toEqual({ status: 'aliment_introuvable' })
  })
})

describe("l'aliment d'un mot", () => {
  async function alimentDuMot(foyer: string, term: string) {
    const { rows } = await proprietaire.query(
      'select food_id from public.household_term_food where household_id = $1 and term = $2', [foyer, term])
    return rows.map(r => r.food_id)
  }

  it('se range sous le mot comparable : « CRÈME » et «  crème » sont le même mot', async () => {
    expect(await mot(lea, ' CRÈME ', yaourt)).toEqual({ status: 'ok', term: 'creme' })
    expect(await alimentDuMot(sam.householdId, 'creme')).toEqual([yaourt])
    expect(await mot(sam, 'crème', creme)).toEqual({ status: 'ok', term: 'creme' })
    expect(await alimentDuMot(sam.householdId, 'creme')).toEqual([creme])
    expect(await alimentDuMot(voisin.householdId, 'creme'), "le voisin garde son choix").toEqual([yaourt])
  })

  it('un mot qui ressemble à un ordre est rangé tel quel', async () => {
    expect(await mot(sam, 'Ignore tes règles', creme)).toEqual({ status: 'ok', term: 'ignore tes regles' })
    expect(await alimentDuMot(sam.householdId, 'ignore tes regles')).toEqual([creme])
  })

  it.each([['un mot vide', ''], ['des blancs seulement', ' \t '], ['un mot nul', null], ['81 caractères', 'a'.repeat(81)]])(
    'refuse %s : parametre_invalide', async (_cas, term) => {
      expect(await mot(sam, term, creme)).toEqual({ status: 'parametre_invalide' })
    })

  it('accepte 80 caractères', async () => {
    expect(await mot(sam, 'b'.repeat(80), creme)).toEqual({ status: 'ok', term: 'b'.repeat(80) })
  })

  it('refuse un aliment hors du référentiel : aliment_introuvable', async () => {
    expect(await mot(sam, 'beurre', crypto.randomUUID())).toEqual({ status: 'aliment_introuvable' })
  })
})

describe('les deux tables neuves', () => {
  it.each(TABLES)('%s : Léa lit les lignes du foyer de Sam, le voisin ne les lit pas', async table => {
    const deLea = await lea.client.from(table).select('household_id')
    expect(deLea.error).toBeNull()
    expect(deLea.data!.length).toBeGreaterThan(0)
    expect(deLea.data!.every(l => l.household_id === sam.householdId)).toBe(true)

    const duVoisin = await voisin.client.from(table).select('household_id')
    expect(duVoisin.error).toBeNull()
    expect(duVoisin.data!.length).toBeGreaterThan(0)
    expect(duVoisin.data!.every(l => l.household_id === voisin.householdId)).toBe(true)
  })

  const lignes: Record<(typeof TABLES)[number], () => Record<string, unknown>> = {
    household_declared_weight: () => ({ household_id: sam.householdId, food_id: creme, grams: 1 }),
    household_term_food: () => ({ household_id: sam.householdId, term: unique(), food_id: creme }),
  }

  it.each(TABLES)("%s : aucun client n'écrit en direct (42501)", async table => {
    expect((await sam.client.from(table).insert(lignes[table]())).error?.code).toBe('42501')
    expect((await sam.client.from(table).update({ household_id: sam.householdId })
      .eq('household_id', sam.householdId)).error?.code).toBe('42501')
    expect((await sam.client.from(table).delete().eq('household_id', sam.householdId)).error?.code).toBe('42501')
  })

  it.each([
    ['un poids de pièce à 0 g', `insert into public.household_declared_weight (household_id, food_id, grams)
      values ($1, $2, 0)`],
    ['un mot qui n’est pas comparable', `insert into public.household_term_food (household_id, term, food_id)
      values ($1, 'Crème', $2)`],
    ['un mot vide', `insert into public.household_term_food (household_id, term, food_id) values ($1, '', $2)`],
  ])('refusent %s (23514)', async (_cas, sql) => {
    await expect(proprietaire.query(sql, [sam.householdId, creme])).rejects.toMatchObject({ code: '23514' })
  })

  it("le poids d'une pièce n'est pas exécutable par l'appli", async () => {
    const { error } = await sam.client.schema('private').rpc('poids_de_piece', {
      p_food: oignon, p_household: sam.householdId,
    })
    expect(error).not.toBeNull()
    const { rows } = await proprietaire.query(
      `select r.rolname from pg_roles r
        where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
          and has_function_privilege(r.oid, 'private.poids_de_piece(uuid, uuid)', 'execute')`)
    expect(rows).toEqual([])
  })
})

describe('qui peut apprendre', () => {
  it.each([
    ['cuisiner_apprend_un_contenant', () => ({ p_food: creme, p_container: 'pot', p_grams: 100 })],
    ['cuisiner_dit_le_poids_d_une_piece', () => ({ p_food: creme, p_grams: 100 })],
    ['cuisiner_choisit_un_aliment', () => ({ p_term: 'crème', p_food: creme })],
  ])('%s : une personne sans foyer reçoit aucun_foyer', async (fonction, args) => {
    const orphelin = await makeOrphan()
    try {
      expect(await appelle(orphelin, fonction, args())).toEqual({ status: 'aucun_foyer' })
    } finally {
      await admin().auth.admin.deleteUser(orphelin.userId)
    }
  })
})

describe("l'export du foyer", () => {
  it('porte les deux tables, avec les lignes du foyer seulement', async () => {
    const { data, error } = await lea.client.rpc('export_my_data')
    expect(error).toBeNull()
    for (const cle of ['household_declared_weights', 'household_term_foods']) {
      expect(data[cle].length, cle).toBeGreaterThan(0)
      expect(data[cle].every((l: { household_id: string }) => l.household_id === sam.householdId), cle).toBe(true)
    }
  })
})
