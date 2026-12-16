/**
 * « Je ne note pas ce jour » et les parts prises (plan Semaine et Frigo, W13c2, W13c3 ; D21, D22 ; critères 38, 42, 68).
 * `public.marque_un_jour` marque ou démarque un jour pour soi seulement : il sort des cartes, de la bulle 4 et des
 * relances (`private.jours_a_renseigner`), sans jamais devenir complet. Manger une part qu'un autre repas prévu portait
 * la lui retire ; quand ce repas est celui d'un autre membre, une `portion_taken_notice` le lui dit, sans notification.
 * `public.lit_les_parts_prises` marque lus les avis de la personne connectée.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris) sauf mention. Les verrous se prouvent entre deux connexions, sur des
 * lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, reculeLArrivee, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-20T10:00:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `prises-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('prises-sam')
  voisin = await makeActor('prises-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
  await reculeLArrivee(c, sam.userId, voisin.userId, lea)
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string | null }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {},
  client: pg.Client = c) {
  await client.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await client.query('set local role authenticated')
  const { rows: [{ r }] } = await client.query(sql, valeurs)
  await client.query('reset role')
  return r as T
}

const marque = (day: string | null, marked: boolean | null, appel: Appel = {}) =>
  comme('select public.marque_un_jour($1, $2) as r', [day, marked], appel)

const semaine = (appel: Appel = {}) => comme('select public.semaine_etat() as r', [], appel)
const jourDe = (week: R, day: string) => week.days.find((d: R) => d.day === day)

async function cartes(personne = sam.userId) {
  const { rows } = await c.query(`select day::text, meal from private.repas_a_rattraper($1, $2)`, [personne, MAINTENANT])
  return rows.map(r => `${r.day} ${r.meal}`)
}

async function aRenseigner(personne = sam.userId, at = MAINTENANT) {
  const { rows } = await c.query('select d::text as day from private.jours_a_renseigner($1, $2) as d', [personne, at])
  return rows.map(r => r.day)
}

async function marques(personne = sam.userId) {
  const { rows } = await c.query('select day::text from public.day_not_noted where person_id = $1 order by day', [personne])
  return rows.map(r => r.day)
}

/** Une case de `personne`, dans l'état donné ; rend son identifiant. */
async function uneCase(personne: string, day: string, meal: string, state: string, portion: string | null = null,
  { skipped = false, foyer = sam.householdId }: { skipped?: boolean, foyer?: string } = {}, client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, portion_id, catchup_skipped, eaten_at)
    values ($1, $2, $3, $4, $5, $6, $7, case when $5 = 'mange' then $3::date + time '12:00' end)
    returning id`, [foyer, personne, day, meal, state, portion, skipped])
  return s.id as string
}

/** Une part de gratin, bonne jusqu'à dimanche. */
async function unePart(foyer = sam.householdId, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, due_on, cooked_on)
    values ($1, 'Gratin dauphinois', 300, 420, 12, 3, 40, 22, 'frigo', 'au_frais', '2026-11-22', '2026-11-19')
    returning id, dish_id`, [foyer])
  return p as { id: string, dish_id: string }
}

async function laCase(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select state, portion_id from public.meal_slot
    where user_profile_id = $1 and day = $2 and meal = $3`, [personne, day, meal])
  return rows[0] as R | undefined
}

async function avis(foyer = sam.householdId) {
  const { rows } = await c.query(`select id, owner_id, taken_by, dish_id, day::text, meal, read_at
    from public.portion_taken_notice where household_id = $1 order by day, meal`, [foyer])
  return rows
}

async function envoisEnAttente() {
  const { rows: [{ n }] } = await c.query(`select count(*)::int as n from public.push_outbox
    where person_id in ($1, $2)`, [sam.userId, lea])
  return n as number
}

const mange = (portion: string) => JSON.stringify([{ type: 'planned_dish', portion_id: portion }])
/** Sam note le repas de `personne` (lui-même par défaut), à l'écran de vendredi midi. */
const note = (day: string, meal: string, items: string, personne = sam.userId, appel: Appel = {}) =>
  comme(`select public.note_un_repas_pour($1, $2, $3, $4, '2026-11-20', 'dejeuner', null, $5, null) as r`,
    [personne, randomUUID(), day, meal, items], appel)

const lit = (ids: unknown, appel: Appel = {}) =>
  comme('select public.lit_les_parts_prises($1::uuid[]) as r', [ids], appel)

describe('« Je ne note pas ce jour »', () => {
  it('marquer lundi : ses cartes et sa part de la bulle 4 disparaissent ; « Je le note finalement » les rend',
    () => dans(async () => {
      const avant = await semaine()
      expect(avant.bubble).toMatchObject({ kind: 'uncaught_meals', count: 14, oldest_day: '2026-11-13' })
      expect(await cartes()).toContain('2026-11-16 dejeuner')

      const r = await marque('2026-11-16', true)

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', day: '2026-11-16', marked: true })
      expect(jourDe(r.week, '2026-11-16').marked).toBe(true)
      expect(r.week.bubble).toMatchObject({ kind: 'uncaught_meals', count: 12 })
      expect(await cartes()).not.toContain('2026-11-16 dejeuner')
      expect(await cartes()).not.toContain('2026-11-16 diner')
      expect(await marques()).toEqual(['2026-11-16'])

      const rendu = await marque('2026-11-16', false)

      expect(rendu).toMatchObject({ status: 'ok', outcome: 'done', day: '2026-11-16', marked: false })
      expect(jourDe(rendu.week, '2026-11-16').marked).toBe(false)
      expect(rendu.week.bubble).toMatchObject({ kind: 'uncaught_meals', count: 14 })
      expect(await marques()).toEqual([])
    }))

  it('rejoué, marquer ou démarquer ne change rien de plus', () => dans(async () => {
    await marque('2026-11-16', true)
    expect(await marque('2026-11-16', true)).toMatchObject({ status: 'ok', outcome: 'already_done', marked: true })
    expect(await marques()).toEqual(['2026-11-16'])

    await marque('2026-11-16', false)
    expect(await marque('2026-11-16', false)).toMatchObject({ status: 'ok', outcome: 'already_done', marked: false })
    expect(await marques()).toEqual([])
  }))

  it('pour soi seulement : le jour de Sam ne touche ni les cartes ni la semaine de Léa', () => dans(async () => {
    await marque('2026-11-16', true)

    expect(await cartes(lea)).toContain('2026-11-16 dejeuner')
    expect(await marques(lea)).toEqual([])
    expect(jourDe(await semaine({ qui: lea }), '2026-11-16').marked).toBe(false)
  }))

  it('un jour marqué n\'est jamais complet à sa place (les moyennes l\'ignorent)', () => dans(async () => {
    await uneCase(sam.userId, '2026-11-16', 'dejeuner', 'saute')
    await marque('2026-11-16', true)

    const { rows: [{ complet }] } = await c.query('select private.jour_complet($1, $2, $3, $4) as complet',
      [sam.householdId, sam.userId, '2026-11-16', MAINTENANT])
    expect(complet).toBe(false)
  }))

  it('de 7 jours en arrière à aujourd\'hui ; avant ou après : cible_impossible, rien d\'écrit', () => dans(async () => {
    expect(await marque('2026-11-13', true)).toMatchObject({ status: 'ok', marked: true })
    expect(await marque('2026-11-20', true)).toMatchObject({ status: 'ok', marked: true })
    expect(await marque('2026-11-12', true)).toEqual({ status: 'cible_impossible' })
    expect(await marque('2026-11-21', true)).toEqual({ status: 'cible_impossible' })
    expect(await marque('2026-11-12', false)).toEqual({ status: 'cible_impossible' })
    // À minuit, Paris a changé de jour : le vendredi 13 sort de la fenêtre.
    expect(await marque('2026-11-13', false, { at: '2026-11-20T23:00:00Z' })).toEqual({ status: 'cible_impossible' })
    expect(await marques()).toEqual(['2026-11-13', '2026-11-20'])
  }))

  it('sans jour ni réponse : donnees_invalides ; sans foyer ou sans personne : aucun_foyer', () => dans(async () => {
    expect(await marque(null, true)).toEqual({ status: 'donnees_invalides' })
    expect(await marque('2026-11-16', null)).toEqual({ status: 'donnees_invalides' })
    expect(await marque('2026-11-16', true, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await marque('2026-11-16', true, { qui: null })).toEqual({ status: 'aucun_foyer' })
    expect(await marques()).toEqual([])
  }))
})

describe('les jours à renseigner (la condition de la relance « Jour à renseigner »)', () => {
  /** Sam arrive au foyer à la création de son profil, le 14 à 23 h 30 UTC : le 15 à Paris. Son Budget compte depuis le
   *  10 (`entre_le`), ce qui ne dit rien des repas. */
  async function arrive(creeLe = '2026-11-14T23:30:00Z', entreLe = '2026-11-10') {
    await c.query('update public.user_profile set entre_le = $2, created_at = $3 where id = $1',
      [sam.userId, entreLe, creeLe])
  }

  it('les jours des 7 derniers où un repas reste à noter, aujourd\'hui exclu, depuis la création du profil à Paris',
    () => dans(async () => {
      await arrive()
      // Aujourd'hui, le midi est à noter dès 15 h : jamais un jour à renseigner.
      expect(await aRenseigner(sam.userId, '2026-11-20T16:00:00+01:00'))
        .toEqual(['2026-11-15', '2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19'])
    }))

  it('hors des jours notés, marqués, ou dont le repas restant est « je ne sais plus »', () => dans(async () => {
    await arrive()
    await uneCase(sam.userId, '2026-11-16', 'dejeuner', 'saute')
    await marque('2026-11-17', true)
    await uneCase(sam.userId, '2026-11-18', 'dejeuner', 'mange')
    await uneCase(sam.userId, '2026-11-18', 'diner', 'saute')
    await uneCase(sam.userId, '2026-11-19', 'dejeuner', 'prevu', null, { skipped: true })
    await uneCase(sam.userId, '2026-11-19', 'diner', 'mange')

    expect(await aRenseigner()).toEqual(['2026-11-15', '2026-11-16'])
  }))

  it('pas avant l\'arrivée au foyer, à l\'instant près : arrivé le 17 à 16 h, Sam n\'a pas à noter le midi du 17',
    () => dans(async () => {
      await arrive('2026-11-17T15:00:00Z')
      await uneCase(sam.userId, '2026-11-18', 'dejeuner', 'mange')
      await uneCase(sam.userId, '2026-11-18', 'diner', 'mange')
      await uneCase(sam.userId, '2026-11-19', 'dejeuner', 'mange')
      await uneCase(sam.userId, '2026-11-19', 'diner', 'mange')
      expect(await aRenseigner()).toEqual(['2026-11-17'])

      await uneCase(sam.userId, '2026-11-17', 'diner', 'mange')
      expect(await aRenseigner()).toEqual([])
    }))

  it('une invitée arrivée en cours de mois : son Budget, qui compte du 1er du mois suivant, ne retarde pas la relance',
    () => dans(async () => {
      await arrive('2026-11-16T09:00:00Z', '2026-12-01')
      expect(await aRenseigner()).toEqual(['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19'])
    }))

  it('chacun les siennes : les jours de Léa ne dépendent pas de ceux de Sam', () => dans(async () => {
    await c.query(`update public.user_profile set entre_le = '2026-11-01', created_at = '2026-11-01' where id = $1`,
      [lea])
    await marque('2026-11-16', true)
    expect(await aRenseigner(lea)).toContain('2026-11-16')
  }))
})

describe('les parts prises', () => {
  it('Sam mange une part que le repas de Léa portait aussi : ce repas la perd, Léa en est avertie, sans envoi',
    () => dans(async () => {
      const gratin = await unePart()
      await uneCase(sam.userId, '2026-11-20', 'dejeuner', 'prevu', gratin.id)
      await uneCase(lea, '2026-11-20', 'diner', 'prevu', gratin.id)
      // Un repas passé de Léa la perd aussi (critère 68).
      await uneCase(lea, '2026-11-18', 'diner', 'prevu', gratin.id)

      expect(await note('2026-11-20', 'dejeuner', mange(gratin.id))).toMatchObject({ status: 'ok', outcome: 'done' })

      expect(await laCase(sam.userId, '2026-11-20', 'dejeuner')).toEqual({ state: 'mange', portion_id: gratin.id })
      expect(await laCase(lea, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: null })
      expect(await laCase(lea, '2026-11-18', 'diner')).toEqual({ state: 'prevu', portion_id: null })
      expect(await avis()).toEqual([
        expect.objectContaining({ owner_id: lea, taken_by: sam.userId, dish_id: gratin.dish_id, day: '2026-11-18',
          meal: 'diner', read_at: null }),
        expect.objectContaining({ owner_id: lea, taken_by: sam.userId, dish_id: gratin.dish_id, day: '2026-11-20',
          meal: 'diner', read_at: null }),
      ])
      expect(await envoisEnAttente()).toBe(0)
      // Critère 38 : la bulle de Léa le lui dit, ses repas perdus sont « rien de prévu ».
      const week = await semaine({ qui: lea })
      expect(week.bubble).toMatchObject({ kind: 'part_taken', taker_first_name: 'prises-sam',
        lost_meals: [{ day: '2026-11-18', meal: 'dinner' }, { day: '2026-11-20', meal: 'dinner' }] })
      expect(week.bubble.ids).toEqual((await avis()).map(a => a.id))
    }))

  it('la part qu\'un autre repas de Sam portait : ce repas la perd, sans avis', () => dans(async () => {
    const gratin = await unePart()
    await uneCase(sam.userId, '2026-11-20', 'dejeuner', 'prevu', gratin.id)
    await uneCase(sam.userId, '2026-11-21', 'diner', 'prevu', gratin.id)

    expect(await note('2026-11-20', 'dejeuner', mange(gratin.id))).toMatchObject({ status: 'ok' })

    expect(await laCase(sam.userId, '2026-11-21', 'diner')).toEqual({ state: 'prevu', portion_id: null })
    expect(await avis()).toEqual([])
  }))

  it('une case notée qui gardait la part n\'est pas touchée', () => dans(async () => {
    const gratin = await unePart()
    await uneCase(sam.userId, '2026-11-20', 'dejeuner', 'prevu', gratin.id)
    await uneCase(lea, '2026-11-19', 'diner', 'saute', gratin.id)

    expect(await note('2026-11-20', 'dejeuner', mange(gratin.id))).toMatchObject({ status: 'ok' })

    expect(await laCase(lea, '2026-11-19', 'diner')).toEqual({ state: 'saute', portion_id: gratin.id })
    expect(await avis()).toEqual([])
  }))
})

describe('lire les parts prises', () => {
  /** Un avis pour `proprio`, écrit en propriétaire. */
  async function unAvis(proprio = lea, foyer = sam.householdId, preneur: string | null = sam.userId) {
    const { rows: [n] } = await c.query(`insert into public.portion_taken_notice
        (id, household_id, owner_id, taken_by, dish_id, day, meal, created_at)
      values (gen_random_uuid(), $1, $2, $3, gen_random_uuid(), '2026-11-20', 'diner', '2026-11-20T09:00:00+01:00')
      returning id`, [foyer, proprio, preneur])
    return n.id as string
  }
  /** Les avis lus, et s'ils l'ont été à l'heure du premier envoi. */
  async function lus() {
    const { rows } = await c.query(`select id, read_at = $1 as au_premier from public.portion_taken_notice
      where read_at is not null order by id`, [MAINTENANT])
    return rows
  }

  it('Léa lit ses avis : la bulle se tait ; rejoué, rien ne change', () => dans(async () => {
    const un = await unAvis()
    const deux = await unAvis()

    const r = await lit([un, deux], { qui: lea })

    expect(r).toMatchObject({ status: 'ok', outcome: 'done' })
    expect(r.week.bubble.kind).not.toBe('part_taken')
    expect(await lus()).toEqual([un, deux].sort().map(id => ({ id, au_premier: true })))

    expect(await lit([un], { qui: lea, at: '2026-11-20T11:00:00+01:00' }))
      .toMatchObject({ status: 'ok', outcome: 'already_done' })
    expect(await lus()).toEqual([un, deux].sort().map(id => ({ id, au_premier: true })))
  }))

  it('un avis qui n\'est pas à moi : introuvable, et rien n\'est lu', () => dans(async () => {
    const deLea = await unAvis()
    const deSam = await unAvis(sam.userId, sam.householdId, lea)
    const duVoisin = await unAvis(voisin.userId, voisin.householdId, null)

    expect(await lit([deLea])).toEqual({ status: 'introuvable' })
    expect(await lit([deSam, deLea])).toEqual({ status: 'introuvable' })
    expect(await lit([deSam, duVoisin])).toEqual({ status: 'introuvable' })
    expect(await lit([deSam, randomUUID()])).toEqual({ status: 'introuvable' })
    expect(await lus()).toEqual([])
  }))

  it('une liste vide, trop longue, avec un doublon ou un nul : donnees_invalides ; sans foyer : aucun_foyer',
    () => dans(async () => {
      const deSam = await unAvis(sam.userId, sam.householdId, lea)
      expect(await lit([])).toEqual({ status: 'donnees_invalides' })
      expect(await lit(null)).toEqual({ status: 'donnees_invalides' })
      expect(await lit([deSam, deSam])).toEqual({ status: 'donnees_invalides' })
      expect(await lit([deSam, null])).toEqual({ status: 'donnees_invalides' })
      expect(await lit([deSam, ...Array.from({ length: 50 }, () => randomUUID())]))
        .toEqual({ status: 'donnees_invalides' })
      expect(await lit([deSam], { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
      expect(await lus()).toEqual([])
    }))
})

describe('les droits', () => {
  it('marquer un jour et lire ses avis : le seul rôle authenticated ; les jours à renseigner et le cœur, aucun',
    async () => {
      const { rows } = await c.query(`select f.nom, r.rolname
        from pg_roles r
        cross join (values ('public.marque_un_jour(date, boolean)'),
                           ('public.lit_les_parts_prises(uuid[])'),
                           ('private.jours_a_renseigner(uuid, timestamptz)'),
                           ('private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz)'),
                           ('private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)')) as f (nom)
        where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
          and has_function_privilege(r.rolname, f.nom, 'execute')
        order by f.nom, r.rolname`)
      expect(rows).toEqual([
        { nom: 'public.lit_les_parts_prises(uuid[])', rolname: 'authenticated' },
        { nom: 'public.marque_un_jour(date, boolean)', rolname: 'authenticated' },
      ])
    })
})

describe('les parts prises, les verrous', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('prises-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }

  it('Sam et Léa mangent ensemble la part que leurs deux repas portaient : Léa attend, puis apprend que Sam l\'a prise',
    async () => {
      const gratin = await unePart(s.householdId, proprio)
      await uneCase(s.userId, '2026-11-20', 'dejeuner', 'prevu', gratin.id, { foyer: s.householdId }, proprio)
      await uneCase(l, '2026-11-20', 'dejeuner', 'prevu', gratin.id, { foyer: s.householdId }, proprio)
      const mangeLe = (o: pg.Client) => o.query(`select public.note_un_repas($1, '2026-11-20', 'dejeuner', '2026-11-20',
        'dejeuner', null, $2) as r`, [randomUUID(), mange(gratin.id)])

      const deSam = await ouvre(s.userId)
      expect((await mangeLe(deSam)).rows[0].r).toMatchObject({ status: 'ok' })
      const deLea = await ouvre(l)
      const r = suivie(mangeLe(deLea))
      await attends(300)
      expect(r.fini).toBe(false)

      await deSam.query('commit')

      expect((await r.p).rows[0].r).toMatchObject({
        status: 'part_plus_disponible',
        today: { meal_row: { state: 'nothing_planned', other_ate_planned: { first_name: 'prises-verrous' } } },
      })
      await deLea.query('rollback')
      const { rows } = await proprio.query(`select owner_id, taken_by from public.portion_taken_notice
        where household_id = $1`, [s.householdId])
      expect(rows).toEqual([{ owner_id: l, taken_by: s.userId }])
    })
})
