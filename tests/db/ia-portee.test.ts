/**
 * Ce que l'assistant lit de l'autre membre du foyer (migration 0471, décision n° 22) : `qui = 'l_autre'` lit la
 * journée et la semaine de l'autre membre du foyer courant, comme l'écran du foyer les montre ; ses faits, son fil,
 * ses signalements et son adresse ne passent jamais, son jour « pas noté » non plus (il reste à lui).
 *
 * Sam et Léa vivent dans le même foyer ; Eve et Zoé dans un autre ; Ugo seul dans le sien. Les lectures sont appelées
 * comme le fera l'API, rôle `authenticated` et `auth.uid()` posé, à midi le 10 mars 2031, dans une transaction annulée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const db = admin()
let sam: Actor
let lea: Actor
let eve: Actor
let zoe: Actor
let ugo: Actor
let orphelin: string
let emailDeLea: string
let c: pg.Client

const AUJOURD_HUI = '2031-03-10'
const DEMAIN = '2031-03-11'
const MIDI = `${AUJOURD_HUI}T12:00:00+01:00`
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i
// Ce qui reste à Léa : son fait retenu, son signalement, son fil (le message d'un tour).
const JAMAIS_DE_LEA = ['cuisine_en_avance', 'temoin-signalement-de-lea', 'temoin-fil-de-lea']

beforeAll(async () => {
  sam = await makeActor('ia-portee-sam')
  lea = await makeActor('ia-portee-lea')
  eve = await makeActor('ia-portee-eve')
  zoe = await makeActor('ia-portee-zoe')
  ugo = await makeActor('ia-portee-ugo')
  orphelin = (await makeOrphan()).userId
  c = await connexion(URL_PG_ADMIN)
  await rejoint(lea, sam)
  await rejoint(zoe, eve)
  emailDeLea = (await c.query('select email from auth.users where id = $1', [lea.userId])).rows[0].email

  await objectif(sam, 2100, 130)
  await objectif(lea, 1777, 77)
  await objectif(zoe, 1999, 99)

  await repas(sam, AUJOURD_HUI, 'dejeuner', 'mange', await part(sam, 'Lentilles de Sam', 480, 31))
  const dejeuner = await repas(lea, AUJOURD_HUI, 'dejeuner', 'mange', await part(lea, 'Dhal de Lea', 500, 30))
  await extra(lea, dejeuner, 'Yaourt de Lea', 120, 8)
  await repas(lea, AUJOURD_HUI, 'diner', 'prevu', await part(lea, 'Curry du foyer', 600, 40))
  await c.query('insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, now())',
    [lea.userId, AUJOURD_HUI])
  await c.query(`insert into public.ia_fait (household_id, person_id, portee, categorie, valeur, revoir_le, cree_le,
                   modifie_le)
                 values ($1, $2, 'moi', 'rythme', 'cuisine_en_avance', now() + interval '6 months', now(), now())`,
  [sam.householdId, lea.userId])
  await c.query(`insert into public.bug_report (id, person_id, text, screen, app_version, device_os, device_browser,
                   state_at, created_at)
                 values (gen_random_uuid(), $1, 'temoin-signalement-de-lea', 'courses', '0.5.0', 'android', 'firefox',
                         now(), now())`, [lea.userId])
  const fil = (await c.query('select private.ia_cree_le_fil($1, $2) as id', [sam.householdId, lea.userId])).rows[0].id
  await c.query(`insert into public.ia_tour (fil_id, id, person_id, empreinte, texte, cree_le)
                 values ($1, gen_random_uuid(), $2, repeat('a', 64), 'temoin-fil-de-lea', now())`, [fil, lea.userId])

  await repas(zoe, AUJOURD_HUI, 'dejeuner', 'mange', await part(zoe, 'temoin-zoe-plat', 550, 25))
})
afterAll(async () => {
  await c.end()
})

async function rejoint(qui: Actor, hote: Actor) {
  expect((await db.from('user_profile').update({ household_id: hote.householdId }).eq('id', qui.userId)).error)
    .toBeNull()
  qui.householdId = hote.householdId
}

async function objectif(personne: Actor, kcal: number, protein: number) {
  expect((await db.from('nutrition_target').insert({
    user_profile_id: personne.userId, household_id: personne.householdId,
    kcal, protein_g: protein, fiber_g: 30, carb_g: 250, fat_g: 70,
  })).error).toBeNull()
}

async function part(personne: Actor, label: string, kcal: number, protein: number) {
  const { data, error } = await db.from('portion').insert({
    household_id: personne.householdId, label, grams: 340, kcal, protein_g: protein, fiber_g: 5, carb_g: 40, fat_g: 15,
    expires_at: '2031-03-20T00:00:00+01:00',
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function repas(personne: Actor, jour: string, meal: string, state: 'prevu' | 'mange', portionId: string) {
  const { data, error } = await db.from('meal_slot').insert({
    household_id: personne.householdId, user_profile_id: personne.userId, day: jour, meal,
    state, portion_id: portionId, eaten_at: state === 'mange' ? new Date().toISOString() : null,
  }).select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function extra(personne: Actor, slotId: string, label: string, kcal: number, protein: number) {
  expect((await db.from('meal_extra').insert({
    household_id: personne.householdId, meal_slot_id: slotId, label, kcal, protein_g: protein, planifie: false,
  })).error).toBeNull()
}

/** Lit comme la personne, dans une transaction annulée ; `avant` joue en superutilisateur, avant la bascule de rôle. */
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

const journee = (personne: string, qui: unknown = 'l_autre', jour: string | null = AUJOURD_HUI) =>
  lit(personne, 'select public.ia_lit_ma_journee($1, $2) as lecture', [jour, qui])
const semaine = (personne: string, qui: unknown = 'l_autre') =>
  lit(personne, 'select public.ia_lit_la_semaine($1, $2) as lecture', [AUJOURD_HUI, qui])

async function toutCeQueLitDeLAutre(personne: string) {
  return JSON.stringify([await journee(personne), await journee(personne, 'l_autre', DEMAIN), await semaine(personne)])
}

describe('l’autre membre du foyer', () => {
  it('rend à Sam la journée de Léa : ses objectifs, ses jauges, ses repas notés et prévus', async () => {
    expect(await journee(sam.userId)).toEqual({
      day: AUJOURD_HUI, not_noted: null, energy: 620, protein: 38,
      goals: { set: true, energy: 1777, protein: 77 },
      meals: [
        {
          meal: 'lunch', state: 'eaten', dish: { name: 'Dhal de Lea', energy: 500, protein: 30 },
          extras: [{ name: 'Yaourt de Lea', energy: 120, protein: 8, planned: false }], extras_total: 1,
        },
        { meal: 'dinner', state: 'planned', dish: { name: 'Curry du foyer', energy: 600, protein: 40 }, extras: [],
          extras_total: 0 },
      ],
    })
  })

  it('a la même journée que celle que Léa lit pour elle, sauf son jour « pas noté »', async () => {
    const sienne = await lit(lea.userId, 'select public.ia_lit_ma_journee($1) as lecture', [AUJOURD_HUI])
    expect(sienne).toMatchObject({ not_noted: true })
    expect(await journee(sam.userId)).toEqual({ ...sienne, not_noted: null })
  })

  it('rend à Sam la semaine de Léa, et les plats du foyer tels qu’il les lit lui-même', async () => {
    const lue = await semaine(sam.userId) as { from: string, days: { day: string, mine: unknown[], household: unknown[] }[] }
    const sienne = await semaine(sam.userId, 'moi') as typeof lue
    expect(lue.days[0].mine).toEqual([
      { meal: 'lunch', state: 'eaten', dish: 'Dhal de Lea' },
      { meal: 'dinner', state: 'planned', dish: 'Curry du foyer' },
    ])
    expect(lue.days.map(j => j.household)).toEqual(sienne.days.map(j => j.household))
  })

  it('rend à Léa la journée de Sam', async () => {
    expect(await journee(lea.userId)).toMatchObject({
      energy: 480, goals: { energy: 2100 }, meals: [{ dish: { name: 'Lentilles de Sam' } }],
    })
  })

  it('lit sa propre journée par défaut, comme avant', async () => {
    const parDefaut = await lit(sam.userId, 'select public.ia_lit_ma_journee($1) as lecture', [AUJOURD_HUI])
    expect(parDefaut).toEqual(await journee(sam.userId, 'moi'))
    expect(parDefaut).toMatchObject({ not_noted: false, goals: { energy: 2100 } })
    expect(await semaine(sam.userId, 'moi')).toEqual(
      await lit(sam.userId, 'select public.ia_lit_la_semaine($1) as lecture', [AUJOURD_HUI]))
  })
})

describe('ce qui ne passe jamais', () => {
  it('ni ses faits, ni son signalement, ni son fil, ni son adresse, ni un prénom, ni un identifiant', async () => {
    const chezSam = await toutCeQueLitDeLAutre(sam.userId)
    expect(chezSam).toContain('Dhal de Lea')
    for (const temoin of [...JAMAIS_DE_LEA, emailDeLea, 'ia-portee-lea', 'ia-portee-sam', 'foyer-ia-portee']) {
      expect(chezSam).not.toContain(temoin)
    }
    expect(chezSam).not.toMatch(UUID)
  })

  it('un autre foyer ne lit rien du nôtre', async () => {
    const chezEve = await toutCeQueLitDeLAutre(eve.userId)
    expect(chezEve).toContain('temoin-zoe-plat')
    for (const temoin of ['Dhal', 'Lentilles', 'Curry', '1777', '2100']) expect(chezEve).not.toContain(temoin)
    expect(await toutCeQueLitDeLAutre(sam.userId)).not.toContain('temoin-zoe')
  })

  it('un ancien membre n’est plus l’autre', async () => {
    const leaPart = async () => { await c.query('update public.user_profile set household_id = $1 where id = $2',
      [ugo.householdId, lea.userId]) }
    await expect(lit(sam.userId, 'select public.ia_lit_ma_journee(null, $1) as lecture', ['l_autre'], leaPart))
      .rejects.toMatchObject({ code: '22023', message: 'ia_pas_d_autre_membre' })
  })
})

describe('les refus', () => {
  it('un foyer d’une seule personne, ou une personne sans foyer, n’a pas d’autre membre', async () => {
    for (const personne of [ugo.userId, orphelin]) {
      await expect(journee(personne)).rejects.toMatchObject({ code: '22023', message: 'ia_pas_d_autre_membre' })
      await expect(semaine(personne)).rejects.toMatchObject({ code: '22023', message: 'ia_pas_d_autre_membre' })
    }
  })

  it('qui est une liste fermée : jamais un identifiant, un prénom ou une valeur vide', async () => {
    for (const qui of [lea.userId, 'lea', 'L_AUTRE', '', null]) {
      await expect(journee(sam.userId, qui)).rejects.toMatchObject({ code: '22023', message: 'ia_qui_invalide' })
      await expect(semaine(sam.userId, qui)).rejects.toMatchObject({ code: '22023', message: 'ia_qui_invalide' })
    }
  })

  it('anon et service_role ne lisent rien', async () => {
    for (const role of ['anon', 'service_role']) {
      for (const requete of ['select public.ia_lit_ma_journee(null, $1) as lecture',
        'select public.ia_lit_la_semaine(null, $1) as lecture', 'select private.ia_personne_lue($1) as lecture']) {
        await expect(lit(sam.userId, requete, ['l_autre'], undefined, role)).rejects.toMatchObject({ code: '42501' })
      }
    }
  })
})
