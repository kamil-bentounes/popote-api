/**
 * La saisie (migration 0230) : `meal_entry` est l'unité de l'annulation, `meal_entry_line` dit quels extras elle a écrits.
 *
 * Seules les fonctions `security definer` des écritures (à venir) y écrivent : ici, le propriétaire (`postgres`) joue leur
 * rôle par une connexion directe. Le client n'a que `select`, sur ses propres saisies. Les gardes figent ce qu'une saisie
 * a promis, quel que soit le rôle qui écrit.
 *
 * Ce fichier ne touche qu'à ses propres foyers : il ne remet jamais la base à zéro.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { randomUUID } from 'node:crypto'
import pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { commeLui, connexion } from './helpers/pg'

const db = admin()
let sam: Actor
let lea: Actor
let proprietaire: pg.Client

const JOUR = '2026-11-20'
const CONTENU = '\\x' + 'ab'.repeat(32)

beforeAll(async () => {
  sam = await makeActor('saisie-sam')
  lea = await makeActor('saisie-lea')
  // Léa rejoint le foyer de Sam : l'isolement par personne n'a de sens que dans un même foyer.
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error).toBeNull()
  proprietaire = await connexion()
})
afterAll(async () => {
  await proprietaire.end()
})

async function caseDe(personne: Actor, jour = JOUR, repas = 'dejeuner') {
  const { data, error } = await db.from('meal_slot').upsert({
    household_id: sam.householdId, user_profile_id: personne.userId, day: jour, meal: repas,
  }, { onConflict: 'household_id,user_profile_id,day,meal' }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function extraSur(slotId: string) {
  const { data, error } = await db.from('meal_extra').insert({
    household_id: sam.householdId, meal_slot_id: slotId, label: 'yaourt', grams: 125, kcal: 70, protein_g: 5,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

type Saisie = { person?: string; day?: string; meal?: string; kind?: string; finalisee?: boolean }

/** Une saisie écrite comme le ferait la fonction d'écriture. */
async function saisie(o: Saisie = {}) {
  const id = randomUUID()
  await proprietaire.query(
    `insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)
     values ($1, $2, $3, $4, $5, $6, $7, $8)`,
    [id, sam.householdId, o.person ?? sam.userId, o.day ?? JOUR, o.meal ?? 'dejeuner', o.kind ?? 'meal',
      o.finalisee ?? true, CONTENU])
  return id
}

async function refus(requete: Promise<unknown>, code: string) {
  await expect(requete).rejects.toMatchObject({ code })
}

/** Chaque cas part sans saisie : une saisie laissée en cours par un autre cas tiendrait la clé naturelle. */
async function sansSaisie(personne: Actor) {
  await proprietaire.query('delete from public.meal_entry where person_id = $1', [personne.userId])
}

describe('la saisie : compatibilité avec l’ancienne appli', () => {
  it('l’ancienne appli écrit un extra sans rien savoir des saisies', async () => {
    const slot = await caseDe(sam)
    const { error } = await sam.client.from('meal_extra')
      .insert({ household_id: sam.householdId, meal_slot_id: slot, label: 'pomme', kcal: 52 })
    expect(error).toBeNull()
  })
})

describe('la clé naturelle : un repas noté vivant par personne, jour et repas', () => {
  it('refuse un second repas vivant, en accepte un après annulation', async () => {
    await sansSaisie(sam)
    const premier = await saisie()
    await refus(saisie(), '23505')
    await proprietaire.query(
      'update public.meal_entry set cancelled_at = now(), version = version + 1 where id = $1', [premier])
    await saisie()
  })

  it('laisse vivre plusieurs ajouts, et un repas sur un autre jour ou un autre repas', async () => {
    await sansSaisie(sam)
    await saisie({ kind: 'addition' })
    await saisie({ kind: 'addition' })
    await saisie()
    await saisie({ meal: 'diner' })
    await saisie({ day: '2026-11-21' })
  })
})

describe('les droits : lecture seule, et par personne', () => {
  it('Sam lit ses saisies et leurs lignes ; Léa, du même foyer, ne lit ni les unes ni les autres', async () => {
    await sansSaisie(sam)
    const id = await saisie()
    await proprietaire.query('insert into public.meal_entry_line (entry_id, extra_id, item_index) values ($1, $2, 0)',
      [id, await extraSur(await caseDe(sam))])

    expect((await sam.client.from('meal_entry').select('id').eq('id', id)).data).toEqual([{ id }])
    expect((await sam.client.from('meal_entry_line').select('entry_id').eq('entry_id', id)).data).toHaveLength(1)
    expect((await lea.client.from('meal_entry').select('id').eq('id', id)).data).toEqual([])
    expect((await lea.client.from('meal_entry_line').select('entry_id').eq('entry_id', id)).data).toEqual([])
  })

  it('un client authentifié ne peut ni insérer, ni modifier, ni supprimer une saisie ou une ligne (42501)', async () => {
    await sansSaisie(sam)
    const id = await saisie()
    const extra = await extraSur(await caseDe(sam))
    const c = await connexion()
    try {
      const essais = [
        [`insert into public.meal_entry (id, household_id, person_id, day, meal, kind, contenu)
          values (gen_random_uuid(), $1, $2, '2026-11-25', 'diner', 'meal', '\\x00')`, [sam.householdId, sam.userId]],
        ['update public.meal_entry set cancelled_at = now(), version = version + 1 where id = $1', [id]],
        ['delete from public.meal_entry where id = $1', [id]],
        ['insert into public.meal_entry_line (entry_id, extra_id, item_index) values ($1, $2, 0)', [id, extra]],
        ['delete from public.meal_entry_line where entry_id = $1', [id]],
      ] as const
      for (const [requete, parametres] of essais) {
        await commeLui(c, sam.userId)
        await refus(c.query(requete, [...parametres]), '42501')
        await c.query('rollback')
      }
    } finally {
      await c.end()
    }
  })
})

describe('les gardes de la saisie', () => {
  const change = (id: string, affectation: string, ...valeurs: unknown[]) =>
    proprietaire.query(`update public.meal_entry set ${affectation} where id = $1`, [id, ...valeurs])

  it('figent son identité : id, foyer, personne, jour, repas, date de création, contenu', async () => {
    await sansSaisie(sam)
    const id = await saisie({ finalisee: false })
    for (const [affectation, valeur] of [
      ['id = $2', randomUUID()],
      ['household_id = $2', lea.householdId],
      ['person_id = $2', lea.userId],
      ['day = $2', '2026-11-19'],
      ['meal = $2', 'diner'],
      ['created_at = $2', '2026-01-01T00:00:00Z'],
      ['contenu = $2', '\\x' + 'cd'.repeat(32)],
    ] as const) {
      await refus(change(id, affectation, valeur), '42501')
    }
  })

  it('laissent la fonction d’écriture finaliser la saisie tant que `finalisee` est faux', async () => {
    await sansSaisie(sam)
    const id = await saisie({ kind: 'addition', finalisee: false })
    await change(id, `kind = 'meal', slot_created = true, prev_state = 'prevu', habit_id = $2`, randomUUID())
    await change(id, 'finalisee = true')
    const { rows } = await proprietaire.query('select kind, finalisee from public.meal_entry where id = $1', [id])
    expect(rows).toEqual([{ kind: 'meal', finalisee: true }])
  })

  it('figent la finalisation une fois posée, et `finalisee` ne repasse jamais à faux', async () => {
    await sansSaisie(sam)
    const id = await saisie({ kind: 'addition' })
    for (const affectation of [
      `kind = 'meal'`, 'slot_created = true', `prev_state = 'saute'`, 'habit_id = gen_random_uuid()', 'tombstone = true',
      'finalisee = false',
    ]) {
      await refus(change(id, affectation), '42501')
    }
  })

  it('n’acceptent l’annulation qu’avec la version suivante, une seule fois, et jamais d’une saisie en cours', async () => {
    await sansSaisie(sam)
    const id = await saisie()
    await refus(change(id, 'cancelled_at = now()'), '42501')
    await refus(change(id, 'cancelled_at = now(), version = version + 2'), '42501')
    await refus(change(id, 'version = version + 1'), '42501')
    await change(id, 'cancelled_at = now(), version = version + 1')
    await refus(change(id, 'cancelled_at = null, version = version + 1'), '42501')
    await refus(change(id, 'cancelled_at = now(), version = version + 1'), '42501')

    const enCours = await saisie({ day: '2026-11-22', finalisee: false })
    await refus(change(enCours, 'cancelled_at = now(), version = version + 1'), '42501')
  })

  it('ne laissent dire si le plat prévu est revenu qu’avec l’annulation, puis le figent', async () => {
    await sansSaisie(sam)
    const id = await saisie()
    await refus(change(id, 'restored_planned = true'), '42501')
    await change(id, 'cancelled_at = now(), version = version + 1, restored_planned = false')
    await refus(change(id, 'restored_planned = true'), '42501')
    await refus(change(id, 'restored_planned = null'), '42501')
  })

  it('laissent la base effacer la part d’une saisie finalisée (clé étrangère `set null`)', async () => {
    await sansSaisie(sam)
    const { data: part, error } = await db.from('portion').insert({
      household_id: sam.householdId, label: 'lasagnes', grams: 400, kcal: 480, protein_g: 31, fiber_g: 4, carb_g: 45, fat_g: 18,
      location: 'frigo', state: 'au_frais', expires_at: new Date(Date.now() + 86_400_000).toISOString(),
    }).select().single()
    expect(error).toBeNull()
    const id = await saisie({ finalisee: false })
    await change(id, 'portion_id = $2, prev_portion_id = $2, finalisee = true', part!.id)
    await refus(change(id, 'portion_id = null'), '42501')

    expect((await db.from('portion').delete().eq('id', part!.id)).error).toBeNull()
    const { rows } = await proprietaire.query(
      'select portion_id, prev_portion_id from public.meal_entry where id = $1', [id])
    expect(rows).toEqual([{ portion_id: null, prev_portion_id: null }])
  })
})

describe('une ligne de saisie ne porte qu’un extra de la case de sa saisie', () => {
  const ligne = (entry: string, extra: string) =>
    proprietaire.query('insert into public.meal_entry_line (entry_id, extra_id, item_index) values ($1, $2, 0)', [entry, extra])

  it('accepte un extra de la même personne, du même jour et du même repas', async () => {
    await sansSaisie(sam)
    await ligne(await saisie(), await extraSur(await caseDe(sam)))
  })

  it('refuse un extra d’une autre personne, d’un autre jour ou d’un autre repas (23514)', async () => {
    await sansSaisie(sam)
    const id = await saisie()
    await refus(ligne(id, await extraSur(await caseDe(lea))), '23514')
    await refus(ligne(id, await extraSur(await caseDe(sam, '2026-11-21'))), '23514')
    await refus(ligne(id, await extraSur(await caseDe(sam, JOUR, 'diner'))), '23514')
  })

  it('refuse qu’on la déplace vers un extra d’une autre case', async () => {
    await sansSaisie(sam)
    const id = await saisie()
    const extra = await extraSur(await caseDe(sam))
    await ligne(id, extra)
    await refus(proprietaire.query('update public.meal_entry_line set extra_id = $2 where entry_id = $1',
      [id, await extraSur(await caseDe(sam, JOUR, 'diner'))]), '23514')
  })
})

describe('la saisie suit la personne', () => {
  it('part avec son profil, lignes comprises', async () => {
    const marc = await makeActor('saisie-marc')
    const id = randomUUID()
    await proprietaire.query(
      `insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)
       values ($1, $2, $3, $4, 'dejeuner', 'meal', true, $5)`, [id, marc.householdId, marc.userId, JOUR, CONTENU])
    const { data: slot } = await db.from('meal_slot')
      .insert({ household_id: marc.householdId, user_profile_id: marc.userId, day: JOUR, meal: 'dejeuner' }).select().single()
    const { data: extra } = await db.from('meal_extra')
      .insert({ household_id: marc.householdId, meal_slot_id: slot!.id, label: 'pain', kcal: 80 }).select().single()
    await proprietaire.query('insert into public.meal_entry_line (entry_id, extra_id, item_index) values ($1, $2, 0)', [id, extra!.id])

    expect((await db.from('user_profile').delete().eq('id', marc.userId)).error).toBeNull()
    const { rows } = await proprietaire.query(
      `select (select count(*) from public.meal_entry where id = $1)::int as saisies,
              (select count(*) from public.meal_entry_line where entry_id = $1)::int as lignes`, [id])
    expect(rows).toEqual([{ saisies: 0, lignes: 0 }])
  })
})
