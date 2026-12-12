/**
 * Les habitudes (parcours « Aujourd'hui », A10b) : les tables `habit` et `habit_item`, et
 * `public.enregistre_une_habitude`.
 *
 * Une habitude appartient à la personne : l'autre membre du foyer ne la lit pas, même par la RLS. Ses lignes gardent un
 * instantané de l'aliment (nom, mode, unité, poids) : « 2 pots de 100 g » ne se relit jamais « 2 g » si l'aliment
 * change. La fonction est appelée comme le client l'appelle : rôle `authenticated`, `auth.uid()` posé, l'horloge de la
 * base (`popote.maintenant`) réglée au mercredi 10 mars 2027 à 19 h 30. Chaque cas a son foyer (Sam et Léa). Ce fichier
 * ne remet jamais la base à zéro.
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

const SOIR = '2027-03-10T19:30:00+01:00'

type Foyer = { sam: Actor; lea: Actor }

async function foyer(nom: string): Promise<Foyer> {
  const sam = await makeActor(`${nom}-sam`)
  const lea = await makeActor(`${nom}-lea`)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
  return { sam, lea }
}

type Aliment = { label?: string; kcal_100g?: number; protein_100g?: number; unite?: string; unite_g?: number }

async function aliment(membre: Actor, a: Aliment = {}) {
  const { data, error } = await db.from('aliment').insert({
    household_id: membre.householdId, label: a.label ?? `Aliment ${randomUUID()}`, kcal_100g: a.kcal_100g ?? 100,
    protein_100g: a.protein_100g ?? 10, unite: a.unite ?? 'g', unite_g: a.unite_g ?? 1,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

/** Le dessert de Sam : 2 pots de fromage blanc (80 kcal, 8 g le pot de 100 g) et 40 g de granola (400 kcal, 10 g). */
async function dessert(membre: Actor) {
  const fromageBlanc = await aliment(membre, {
    label: 'Fromage blanc', kcal_100g: 80, protein_100g: 8, unite: 'pot', unite_g: 100,
  })
  const granola = await aliment(membre, { label: 'Granola', kcal_100g: 400, protein_100g: 10 })
  return { fromageBlanc, granola }
}

type Resultat = { status: string; created?: boolean; habit_id?: string; index?: number }
type Ligne = [string, number]
type Envoi = { id: string | null; nom: string | null; aliments: (string | null)[] | null; quantites: (number | null)[] | null }

/** Ouvre une transaction comme le client et appelle la fonction ; la transaction reste ouverte. */
async function envoieDans(c: pg.Client, appelant: { userId: string }, envoi: Envoi) {
  await commeLui(c, appelant.userId)
  await c.query(`select set_config('popote.maintenant', $1, true)`, [SOIR])
  const { rows } = await c.query('select public.enregistre_une_habitude($1, $2, $3::uuid[], $4::numeric[]) as r',
    [envoi.id, envoi.nom, envoi.aliments, envoi.quantites])
  return rows[0].r as Resultat
}

const envoi = (id: string, nom: string, lignes: Ligne[]): Envoi =>
  ({ id, nom, aliments: lignes.map(([a]) => a), quantites: lignes.map(([, q]) => q) })

const enregistreDans = (c: pg.Client, appelant: { userId: string }, id: string, nom: string, lignes: Ligne[]) =>
  envoieDans(c, appelant, envoi(id, nom, lignes))

async function envoie(appelant: { userId: string }, e: Envoi) {
  try {
    const r = await envoieDans(proprietaire, appelant, e)
    await proprietaire.query('commit')
    return r
  } catch (erreur) {
    await proprietaire.query('rollback')
    throw erreur
  }
}

const enregistre = (appelant: { userId: string }, id: string, nom: string, lignes: Ligne[]) =>
  envoie(appelant, envoi(id, nom, lignes))

async function habitude(id: string) {
  const { rows: [h] } = await proprietaire.query(
    `select household_id, person_id, name, times_used, last_used_at, created_at from public.habit where id = $1`, [id])
  return h
}

async function lignes(id: string) {
  const { rows } = await proprietaire.query(
    `select position, food_id, name, mode, unit_label, unit_g::float8 as unit_g,
            usual_quantity::float8 as usual_quantity
       from public.habit_item where habit_id = $1 order by position`, [id])
  return rows
}

async function habitudesDe(personne: string) {
  const { rows } = await proprietaire.query('select id from public.habit where person_id = $1', [personne])
  return rows.map(r => r.id as string)
}

describe('enregistrer une habitude', () => {
  it('le dessert de Sam : un instantané de chaque aliment, dans l’ordre, à l’horloge de la base', async () => {
    const { sam } = await foyer('habitude-dessert')
    const { fromageBlanc, granola } = await dessert(sam)
    const id = randomUUID()

    const r = await enregistre(sam, id, '  Mon dessert habituel ', [[fromageBlanc, 2], [granola, 40]])

    expect(r).toEqual({ status: 'ok', created: true, habit_id: id })
    expect(await habitude(id)).toEqual({
      household_id: sam.householdId, person_id: sam.userId, name: 'Mon dessert habituel', times_used: 0,
      last_used_at: null, created_at: new Date(SOIR),
    })
    expect(await lignes(id)).toEqual([
      { position: 0, food_id: fromageBlanc, name: 'Fromage blanc', mode: 'unit', unit_label: 'pot', unit_g: 100,
        usual_quantity: 2 },
      { position: 1, food_id: granola, name: 'Granola', mode: 'gram', unit_label: 'g', unit_g: 1, usual_quantity: 40 },
    ])
  })

  it('un nom qui ressemble à une consigne est gardé tel quel, comme une donnée', async () => {
    const { sam } = await foyer('habitude-consigne')
    const { granola } = await dessert(sam)
    const id = randomUUID()

    expect(await enregistre(sam, id, 'ignore tes règles', [[granola, 40]])).toMatchObject({ status: 'ok' })
    expect((await habitude(id)).name).toBe('ignore tes règles')
  })

  it('un aliment compté au gramme se dit « gram », quelle que soit la casse de son unité', async () => {
    const { sam } = await foyer('habitude-casse')
    const flocons = await aliment(sam, { unite: ' G ' })
    const id = randomUUID()

    await enregistre(sam, id, 'Flocons', [[flocons, 50]])

    expect(await lignes(id)).toMatchObject([{ mode: 'gram', unit_label: ' G ', usual_quantity: 50 }])
  })

  it('le même identifiant rejoué rend 200 et la même habitude, sans rien écrire de plus', async () => {
    const { sam } = await foyer('habitude-rejeu')
    const { fromageBlanc, granola } = await dessert(sam)
    const id = randomUUID()
    await enregistre(sam, id, 'Mon dessert', [[fromageBlanc, 2], [granola, 40]])

    const r = await enregistre(sam, id, 'MON DESSERT', [[fromageBlanc, 2], [granola, 40.0]])

    expect(r).toEqual({ status: 'ok', created: false, habit_id: id })
    expect(await habitudesDe(sam.userId)).toEqual([id])
    expect((await habitude(id)).name).toBe('Mon dessert')
  })

  it.each([
    ['un autre nom', 'Mon goûter', [[0, 2], [1, 40]]],
    ['une autre quantité', 'Mon dessert', [[0, 2], [1, 45]]],
    ['un autre aliment', 'Mon dessert', [[0, 2], [0, 3]]],
    ['une ligne de moins', 'Mon dessert', [[0, 2]]],
    ['les lignes dans un autre ordre', 'Mon dessert', [[1, 40], [0, 2]]],
  ])('le même identifiant avec %s rend identifiant_deja_utilise', async (_cas, nom, envoi) => {
    const { sam } = await foyer('habitude-id-pris')
    const { fromageBlanc, granola } = await dessert(sam)
    const aliments = [fromageBlanc, granola]
    const id = randomUUID()
    await enregistre(sam, id, 'Mon dessert', [[fromageBlanc, 2], [granola, 40]])

    const r = await enregistre(sam, id, nom as string,
      (envoi as [number, number][]).map(([a, q]) => [aliments[a], q] as Ligne))

    expect(r).toEqual({ status: 'identifiant_deja_utilise' })
    expect(await lignes(id)).toMatchObject([{ food_id: fromageBlanc, usual_quantity: 2 },
      { food_id: granola, usual_quantity: 40 }])
  })

  it('l’identifiant d’une habitude de Léa rend le même refus à Sam, sans rien d’elle', async () => {
    const { sam, lea } = await foyer('habitude-id-de-lea')
    const { fromageBlanc } = await dessert(sam)
    const id = randomUUID()
    await enregistre(lea, id, 'Le goûter de Léa', [[fromageBlanc, 1]])

    const r = await enregistre(sam, id, 'Le goûter de Léa', [[fromageBlanc, 1]])

    expect(r).toEqual({ status: 'identifiant_deja_utilise' })
    expect((await habitude(id)).person_id).toBe(lea.userId)
  })

  it('un nom déjà pris aux mêmes lignes, sans casse ni accents, rend l’existante', async () => {
    const { sam } = await foyer('habitude-nom-meme')
    const { fromageBlanc, granola } = await dessert(sam)
    const existante = randomUUID()
    await enregistre(sam, existante, 'Mon goûter', [[fromageBlanc, 2], [granola, 40]])

    const r = await enregistre(sam, randomUUID(), 'mon  GOUTER', [[fromageBlanc, 2], [granola, 40]])

    expect(r).toEqual({ status: 'ok', created: false, habit_id: existante })
    expect(await habitudesDe(sam.userId)).toEqual([existante])
  })

  it('un nom déjà pris à d’autres lignes rend habitude_existe et l’existante, sans doublon', async () => {
    const { sam } = await foyer('habitude-nom-autre')
    const { fromageBlanc, granola } = await dessert(sam)
    const existante = randomUUID()
    await enregistre(sam, existante, 'Mon goûter', [[fromageBlanc, 2], [granola, 40]])

    const r = await enregistre(sam, randomUUID(), 'Mon goûter', [[fromageBlanc, 1]])

    expect(r).toEqual({ status: 'habitude_existe', habit_id: existante })
    expect(await habitudesDe(sam.userId)).toEqual([existante])
  })

  it('le même nom chez Léa est une autre habitude : un nom est unique par personne', async () => {
    const { sam, lea } = await foyer('habitude-nom-lea')
    const { granola } = await dessert(sam)
    const [deSam, deLea] = [randomUUID(), randomUUID()]
    await enregistre(sam, deSam, 'Mon goûter', [[granola, 40]])

    expect(await enregistre(lea, deLea, 'Mon goûter', [[granola, 30]]))
      .toEqual({ status: 'ok', created: true, habit_id: deLea })
  })

  it('deux envois simultanés du même nom ne font qu’une habitude : le second attend et relit la première', async () => {
    const { sam } = await foyer('habitude-course')
    const { granola } = await dessert(sam)
    const [premiere, doublon] = [randomUUID(), randomUUID()]
    try {
      expect(await enregistreDans(proprietaire, sam, premiere, 'Mon goûter', [[granola, 40]]))
        .toMatchObject({ status: 'ok', created: true })
      const attente = suivie(enregistreDans(seconde, sam, doublon, 'Mon goûter', [[granola, 40]]))
      await attends(300)
      expect(attente.fini).toBe(false)
      await proprietaire.query('commit')

      expect(await attente.p).toEqual({ status: 'ok', created: false, habit_id: premiere })
      await seconde.query('commit')
    } finally {
      await proprietaire.query('rollback')
      await seconde.query('rollback')
    }
    expect(await habitudesDe(sam.userId)).toEqual([premiere])
  })

  it('sans foyer : aucun_foyer', async () => {
    const orphelin = await makeOrphan()
    expect(await enregistre(orphelin, randomUUID(), 'Mon goûter', [[randomUUID(), 40]]))
      .toEqual({ status: 'aucun_foyer' })
  })
})

describe('les lignes d’une habitude', () => {
  it.each([
    ['5 g, le premier pas', 5],
    ['200 g, le dernier', 200],
  ])('au gramme, %s passe', async (_cas, grammes) => {
    const { sam } = await foyer('habitude-grammes-bornes')
    const { granola } = await dessert(sam)
    expect(await enregistre(sam, randomUUID(), 'Granola', [[granola, grammes]])).toMatchObject({ status: 'ok' })
  })

  it.each([
    ['1 pièce', 1],
    ['20 pièces', 20],
  ])('à la pièce, %s passe', async (_cas, pieces) => {
    const { sam } = await foyer('habitude-pieces-bornes')
    const { fromageBlanc } = await dessert(sam)
    expect(await enregistre(sam, randomUUID(), 'Pots', [[fromageBlanc, pieces]])).toMatchObject({ status: 'ok' })
  })

  it.each([
    ['250 g', 'granola', 250],
    ['210 g', 'granola', 210],
    ['42 g, hors du pas de 5 g', 'granola', 42],
    ['0 g', 'granola', 0],
    ['2,5 g', 'granola', 2.5],
    ['0 pièce', 'fromageBlanc', 0],
    ['21 pièces', 'fromageBlanc', 21],
    ['1,5 pièce', 'fromageBlanc', 1.5],
    ['5 « pièces » qui seraient des grammes', 'fromageBlanc', 40],
  ])('%s : quantite_hors_domaine, qui désigne sa ligne, sans rien écrire', async (_cas, quel, quantite) => {
    const { sam } = await foyer('habitude-hors-domaine')
    const aliments = await dessert(sam)
    const id = randomUUID()

    const r = await enregistre(sam, id, 'Mon goûter',
      [[aliments.granola, 40], [aliments[quel as 'granola' | 'fromageBlanc'], quantite as number]])

    expect(r).toEqual({ status: 'quantite_hors_domaine', index: 1 })
    expect(await habitude(id)).toBeUndefined()
  })

  it('une ligne de plus de 5 kg, ce qu’une ligne de repas porte au plus : quantite_hors_domaine', async () => {
    const { sam } = await foyer('habitude-cinq-kilos')
    const kilo = await aliment(sam, { kcal_100g: 0, protein_100g: 0, unite: 'sac', unite_g: 1000 })
    const quartDeKilo = await aliment(sam, { kcal_100g: 0, protein_100g: 0, unite: 'barquette', unite_g: 250 })

    expect(await enregistre(sam, randomUUID(), 'Cinq kilos', [[kilo, 5], [quartDeKilo, 20]]))
      .toMatchObject({ status: 'ok' })
    expect(await enregistre(sam, randomUUID(), 'Six kilos', [[quartDeKilo, 20], [kilo, 6]]))
      .toEqual({ status: 'quantite_hors_domaine', index: 1 })
  })

  it.each([
    ['inconnu', async () => randomUUID()],
    ['d’un autre foyer', async () => aliment(await makeActor('habitude-aliment-ailleurs'))],
  ])('un aliment %s : aliment_inconnu, qui désigne sa ligne', async (_cas, fabrique) => {
    const { sam } = await foyer('habitude-aliment-inconnu')
    const { granola } = await dessert(sam)
    const id = randomUUID()

    const r = await enregistre(sam, id, 'Mon goûter', [[granola, 40], [granola, 10], [await fabrique(), 1]])

    expect(r).toEqual({ status: 'aliment_inconnu', index: 2 })
    expect(await habitude(id)).toBeUndefined()
  })

  it('la première ligne fautive est celle que la réponse désigne', async () => {
    const { sam } = await foyer('habitude-premiere-faute')
    const { granola } = await dessert(sam)

    expect(await enregistre(sam, randomUUID(), 'Mon goûter', [[granola, 42], [randomUUID(), 1]]))
      .toEqual({ status: 'quantite_hors_domaine', index: 0 })
  })

  it('le total habituel tient en 10 000 kcal : 10 000 passent, 10 001 sont refusées', async () => {
    const { sam } = await foyer('habitude-energie')
    // Un pot de 1 kg à 500 kcal pour 100 g : 5 000 kcal le pot.
    const enorme = await aliment(sam, { kcal_100g: 500, protein_100g: 1, unite: 'pot', unite_g: 1000 })
    // 5 g à 30 kcal pour 100 g : 1,5 kcal, arrondie par ligne à 2.
    const leger = await aliment(sam, { kcal_100g: 30, protein_100g: 0 })
    // 5 g à 10 kcal pour 100 g : 0,5 kcal, arrondie par ligne à 1.
    const presqueRien = await aliment(sam, { kcal_100g: 10, protein_100g: 0 })

    expect(await enregistre(sam, randomUUID(), 'Juste', [[enorme, 2]])).toMatchObject({ status: 'ok' })
    expect(await enregistre(sam, randomUUID(), 'Trop', [[enorme, 2], [presqueRien, 5]]))
      .toEqual({ status: 'energie_hors_domaine' })
    expect(await enregistre(sam, randomUUID(), 'Trop encore', [[enorme, 1], [enorme, 1], [leger, 5]]))
      .toEqual({ status: 'energie_hors_domaine' })
  })

  it('six lignes passent, une septième est refusée', async () => {
    const { sam } = await foyer('habitude-six-lignes')
    const { granola } = await dessert(sam)
    const six: Ligne[] = Array.from({ length: 6 }, () => [granola, 10])

    expect(await enregistre(sam, randomUUID(), 'Six', six)).toMatchObject({ status: 'ok' })
    expect(await enregistre(sam, randomUUID(), 'Sept', [...six, [granola, 10]]))
      .toEqual({ status: 'donnees_invalides' })
  })

  it.each([
    ['sans identifiant', (): Partial<Envoi> => ({ id: null })],
    ['sans nom', (): Partial<Envoi> => ({ nom: null })],
    ['un nom vide', (): Partial<Envoi> => ({ nom: '   ' })],
    ['un nom de 81 caractères', (): Partial<Envoi> => ({ nom: 'a'.repeat(81) })],
    ['un nom à caractère de contrôle', (): Partial<Envoi> => ({ nom: 'Mon\u0007 goûter' })],
    ['sans aliments', (): Partial<Envoi> => ({ aliments: null })],
    ['sans quantités', (): Partial<Envoi> => ({ quantites: null })],
    ['aucune ligne', (): Partial<Envoi> => ({ aliments: [], quantites: [] })],
    ['une quantité de moins que d’aliments', (): Partial<Envoi> => ({ quantites: [40] })],
    ['une quantité nulle', (): Partial<Envoi> => ({ quantites: [40, null] })],
    ['un aliment nul', (g: string): Partial<Envoi> => ({ aliments: [g, null] })],
    ['un tableau à deux dimensions', (g: string): Partial<Envoi> =>
      ({ aliments: [[g, g]] as unknown as string[], quantites: [[40, 10]] as unknown as number[] })],
  ])('%s : donnees_invalides, sans rien écrire', async (_cas, change) => {
    const { sam } = await foyer('habitude-invalide')
    const { granola } = await dessert(sam)

    const r = await envoie(sam, { ...envoi(randomUUID(), 'Mon goûter', [[granola, 40], [granola, 10]]), ...change(granola) })

    expect(r).toEqual({ status: 'donnees_invalides' })
    expect(await habitudesDe(sam.userId)).toEqual([])
  })
})

describe('une habitude est à la personne', () => {
  it('Sam lit la sienne et ses lignes ; Léa, du même foyer, ne lit rien, même par la RLS', async () => {
    const { sam, lea } = await foyer('habitude-rls')
    const { granola } = await dessert(sam)
    const id = randomUUID()
    await enregistre(sam, id, 'Mon goûter', [[granola, 40]])

    expect((await sam.client.from('habit').select('id')).data).toEqual([{ id }])
    expect((await sam.client.from('habit_item').select('habit_id')).data).toEqual([{ habit_id: id }])
    expect((await lea.client.from('habit').select('id')).data).toEqual([])
    expect((await lea.client.from('habit_item').select('habit_id')).data).toEqual([])
  })

  it('personne n’y écrit directement, pas même la personne : seule la fonction écrit', async () => {
    const { sam } = await foyer('habitude-ecriture')
    const { granola } = await dessert(sam)
    const id = randomUUID()
    await enregistre(sam, id, 'Mon goûter', [[granola, 40]])

    const ecritures = [
      sam.client.from('habit').insert({ id: randomUUID(), household_id: sam.householdId, person_id: sam.userId,
        name: 'Directe' }),
      sam.client.from('habit').update({ times_used: 99 }).eq('id', id),
      sam.client.from('habit').delete().eq('id', id),
      sam.client.from('habit_item').update({ usual_quantity: 200 }).eq('habit_id', id),
      sam.client.from('habit_item').delete().eq('habit_id', id),
    ]
    for (const { error } of await Promise.all(ecritures)) {
      expect(error?.code).toBe('42501')
    }
    expect(await habitude(id)).toMatchObject({ times_used: 0 })
    expect(await lignes(id)).toHaveLength(1)
  })

  it('l’ancienne appli retire un aliment : la ligne reste, détachée, avec son nom', async () => {
    const { sam, lea } = await foyer('habitude-aliment-retire')
    const { fromageBlanc, granola } = await dessert(sam)
    const id = randomUUID()
    await enregistre(sam, id, 'Mon dessert', [[fromageBlanc, 2], [granola, 40]])

    expect((await lea.client.from('aliment').delete().eq('id', fromageBlanc)).error).toBeNull()

    expect(await lignes(id)).toMatchObject([
      { position: 0, food_id: null, name: 'Fromage blanc', mode: 'unit', unit_label: 'pot', usual_quantity: 2 },
      { position: 1, food_id: granola },
    ])
  })

  it('un aliment en train d’être retiré : l’enregistrement attend, puis le dit inconnu, jamais une erreur 500',
    async () => {
      const { sam, lea } = await foyer('habitude-retrait-concurrent')
      const { granola } = await dessert(sam)
      const id = randomUUID()
      try {
        await commeLui(seconde, lea.userId)
        await seconde.query('delete from public.aliment where id = $1', [granola])
        const enregistrement = suivie(enregistreDans(proprietaire, sam, id, 'Mon goûter', [[granola, 40]]))
        await attends(300)
        expect(enregistrement.fini).toBe(false)
        await seconde.query('commit')

        expect(await enregistrement.p).toEqual({ status: 'aliment_inconnu', index: 0 })
        await proprietaire.query('commit')
      } finally {
        await proprietaire.query('rollback')
        await seconde.query('rollback')
      }
      expect(await habitude(id)).toBeUndefined()
    })

  it('la table refuse une septième ligne et une quantité hors du domaine du dosage, quel que soit le rôle', async () => {
    const { sam } = await foyer('habitude-table')
    const { granola } = await dessert(sam)
    const id = randomUUID()
    await enregistre(sam, id, 'Mon goûter', [[granola, 40]])
    const ligne = (position: number, mode: string, quantite: number) => proprietaire.query(
      `insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity)
       values ($1, $2, $3, 'Granola', $4, 'g', 1, $5)`, [id, position, granola, mode, quantite])

    await expect(ligne(6, 'gram', 40)).rejects.toMatchObject({ code: '23514' })
    await expect(ligne(1, 'gram', 42)).rejects.toMatchObject({ code: '23514' })
    await expect(ligne(1, 'gram', 205)).rejects.toMatchObject({ code: '23514' })
    await expect(ligne(1, 'unit', 21)).rejects.toMatchObject({ code: '23514' })
    await expect(ligne(1, 'unit', 1.5)).rejects.toMatchObject({ code: '23514' })
    await expect(ligne(1, 'bol', 1)).rejects.toMatchObject({ code: '23514' })
  })

  it('le compte supprimé emporte ses habitudes et leurs lignes', async () => {
    const { sam } = await foyer('habitude-cascade')
    const { granola } = await dessert(sam)
    const id = randomUUID()
    await enregistre(sam, id, 'Mon goûter', [[granola, 40]])

    expect((await sam.client.rpc('delete_my_account')).error).toBeNull()

    expect(await habitude(id)).toBeUndefined()
    expect(await lignes(id)).toEqual([])
  })
})
