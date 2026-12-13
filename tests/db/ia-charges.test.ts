/**
 * Déclarer ses charges à l'assistant (migration 0470) : `public.budget_lit_brouillon` relit le Budget sous la session
 * de la personne ; un bloc `charges` validé pose chaque ligne par `public.budget_pose_une_charge`, toutes ou aucune, le
 * verrou Budget du foyer pris avant le fil.
 *
 * Chaque scénario joue dans une transaction annulée, le mardi 4 mars 2030 à 19 h 30 de Paris : la pile locale sert à
 * d'autres bancs. Le scénario à deux sessions valide ses lignes, retirées avec le foyer à la fin.
 */
import { createHash, randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { attends, connexion, suivie, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

const ROLES = ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']
const T = '2030-03-04T18:30:00Z'
const AUJOURDHUI = '2030-03-04'

type Ligne = Record<string, unknown>
type Bloc = { id: string, version: number, etat: string, resultat: Record<string, unknown> | null }
type Reponse = { issue: string, replay?: boolean, conclusion?: boolean, motif?: string, ligne?: number, bloc?: Bloc }
type Monde = { f: string, sam: string, lea: string }

const empreinte = (texte: string): string => createHash('sha256').update(texte).digest('hex')

async function personne(foyerId: string, client: pg.Client): Promise<string> {
  const id = randomUUID()
  await client.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await client.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `charges-${id.slice(0, 6)}`])
  return id
}

/** Ce que `p` fait sous sa propre session, comme le client : rôle `authenticated`, `auth.uid()` = elle. */
async function enTantQue<T>(p: string, requete: string, parametres: unknown[] = [], client = admin): Promise<T> {
  await client.query(`select set_config('popote.maintenant', $1, true), set_config('request.jwt.claims', $2, true)`,
    [T, JSON.stringify({ sub: p, role: 'authenticated' })])
  await client.query('set local role authenticated')
  const { rows } = await client.query(requete, parametres)
  await client.query('reset role')
  return rows[0].r as T
}

/** Sam et Léa ; le budget démarré (`avecBudget`), chacun a sa place. */
async function monde({ avecBudget = true, client = admin } = {}): Promise<Monde> {
  const f = randomUUID()
  await client.query('insert into public.household (id, name) values ($1, $2)', [f, `charges-${f.slice(0, 8)}`])
  foyers.push(f)
  const sam = await personne(f, client)
  const lea = await personne(f, client)
  if (avecBudget) {
    expect(await enTantQue(sam, 'select public.budget_demarre() as r', [], client)).toMatchObject({ status: 'ok' })
  }
  return { f, sam, lea }
}

const ligne = (champs: Ligne = {}): Ligne => ({
  label: 'Électricité', code: 'electricity', theme: 1, amount_cents: 6500, period: 'month', due_month: null,
  nature: 'fixed', scope: 'shared', ...champs,
})

/** Une charge posée par `p` comme l'écran Budget la pose. */
async function pose(p: string, champs: Ligne, client = admin): Promise<Record<string, unknown>> {
  const l = ligne(champs)
  const place = l.scope === 'mine'
    ? (await client.query('select id from public.budget_seat where person_id = $1', [p])).rows[0].id
    : null
  return enTantQue(p, `select public.budget_pose_une_charge($1, $2, $3, $4, $5, $6::smallint, $7::bigint, $8, $9::smallint,
                                                            $10) as r`,
  [randomUUID(), l.scope === 'mine' ? 'seat' : 'shared', place, l.label, l.code, l.theme, l.amount_cents, l.period,
    l.due_month, l.nature], client)
}

/** Un bloc `charges` proposé par un tour de l'assistant, comme l'API l'écrit (`popote_api`) ; le tour fermé. */
async function propose(f: string, p: string, lignes: Ligne[], client = admin): Promise<{ fil: string, bloc: string }> {
  const appel = async (requete: string, parametres: unknown[]) => {
    await client.query(`select set_config('popote.maintenant', $1, true)`, [T])
    await client.query('set local role popote_api')
    const { rows } = await client.query(requete, parametres)
    await client.query('reset role')
    return rows[0]
  }
  const fil = (await appel('select private.ia_cree_le_fil($1, $2) as id', [f, p])).id
  const tour = randomUUID()
  const { jeton } = await appel('select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
    [f, p, fil, tour, empreinte(tour), 'Mes charges du logement'])
  const { bloc } = await appel(`select private.ia_cree_le_bloc($1, $2, $3, $4, 'charges', $5, true) as bloc`,
    [f, p, fil, jeton, JSON.stringify({ lines: lignes })])
  await appel(`select private.ia_ferme_le_tour($1, $2, $3, $4, $5, 'fini', 'bloc', '{}', gen_random_uuid())`,
    [f, p, fil, jeton, tour])
  return { fil, bloc: bloc.id }
}

const valide = (p: string, fil: string, bloc: string, { action = 'valider', client = admin } = {}): Promise<Reponse> =>
  enTantQue(p, 'select public.ia_valide_le_bloc($1, $2, 1, $3, $4, $5) as r',
    [fil, bloc, action, AUJOURDHUI, 'diner'], client)

const brouillon = (p: string, client = admin): Promise<Record<string, unknown>> =>
  enTantQue(p, 'select public.budget_lit_brouillon() as r', [], client)

const charges = async (f: string, client = admin): Promise<Ligne[]> =>
  (await client.query(
    `select id, label, code, theme, amount_cents::int as amount_cents, scope from public.budget_charge
      where household_id = $1 order by label`, [f])).rows
const blocEnBase = async (id: string): Promise<Bloc> =>
  (await admin.query('select * from public.ia_bloc where id = $1', [id])).rows[0]

async function scenario(corps: () => Promise<void>): Promise<void> {
  await admin.query('begin')
  try {
    await corps()
  } finally {
    await admin.query('rollback')
  }
}

/** L'erreur que lève `essai`, la transaction du scénario rendue utilisable ensuite. */
async function refus(essai: () => Promise<unknown>): Promise<{ code: string, message: string }> {
  await admin.query('savepoint refus')
  try {
    await essai()
  } catch (erreur) {
    await admin.query('rollback to savepoint refus')
    return erreur as { code: string, message: string }
  }
  throw new Error('aucun refus')
}

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les droits', () => {
  it('`authenticated` seul lit le brouillon et valide ; la pose des lignes n’est à aucun rôle', async () => {
    const fonctions: [string, string[]][] = [
      ['public.budget_lit_brouillon()', ['authenticated']],
      ['public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)', ['authenticated']],
      ['private.ia_pose_les_charges(uuid, jsonb)', []],
      ['private.ia_charge_de_la_ligne(uuid, bigint)', []],
    ]
    for (const [fonction, admis] of fonctions) {
      for (const role of ROLES) {
        const { rows } = await admin.query(`select has_function_privilege($1, $2, 'execute') as ok`, [role, fonction])
        expect([fonction, role, rows[0].ok]).toEqual([fonction, role, admis.includes(role)])
      }
    }
  })
})

describe('le brouillon', () => {
  it('sans budget : ni état ni thème ni charge', async () => {
    await scenario(async () => {
      const m = await monde({ avecBudget: false })

      expect(await brouillon(m.sam)).toEqual({ etat: null, theme: null, charges: [] })
    })
  })

  it('les charges à deux et les siennes, par thème, sans identifiant ni place ; ni celles de l’autre, ni un autre foyer',
    async () => {
      await scenario(async () => {
        const m = await monde()
        const voisins = await monde()
        await pose(m.sam, { label: 'Assurance auto', code: 'car_insurance', theme: 3, amount_cents: 4200 })
        await pose(m.sam, { scope: 'mine', label: 'Forfait mobile', code: 'mobile_plan', theme: 5, amount_cents: 1000 })
        await pose(m.lea, { scope: 'mine', label: 'Salle de sport', code: 'gym', theme: 5, amount_cents: 3000 })
        await pose(m.sam, { label: 'Taxe foncière', code: 'property_tax', amount_cents: 90000, period: 'year',
          due_month: 10 })
        await pose(voisins.sam, { label: 'Loyer', code: 'rent', amount_cents: 80000 })
        await admin.query('update public.budget_plan set draft_step = $2, draft_theme = 3 where household_id = $1',
          [m.f, 'charges'])

        expect(await brouillon(m.sam)).toEqual({
          etat: 'drafting',
          theme: 3,
          charges: [
            { label: 'Taxe foncière', code: 'property_tax', theme: 1, amount_cents: 90000, period: 'year', due_month: 10,
              nature: 'fixed', scope: 'shared' },
            { label: 'Assurance auto', code: 'car_insurance', theme: 3, amount_cents: 4200, period: 'month',
              due_month: null, nature: 'fixed', scope: 'shared' },
            { label: 'Forfait mobile', code: 'mobile_plan', theme: 5, amount_cents: 1000, period: 'month',
              due_month: null, nature: 'fixed', scope: 'mine' },
          ],
        })
      })
    })
})

describe('valider un bloc `charges`', () => {
  it('pose chaque ligne sous un identifiant tiré du bloc, puis passe le bloc `valide` et le fil `conclusion_due`',
    async () => {
      await scenario(async () => {
        const m = await monde()
        const lignes = [
          ligne(),
          ligne({ label: 'Eau', code: 'water', amount_cents: 9000, period: 'quarter', due_month: 2 }),
          ligne({ scope: 'mine', label: 'Forfait mobile', code: 'mobile_plan', theme: 5, amount_cents: 1000 }),
        ]
        const { fil, bloc } = await propose(m.f, m.sam, lignes)

        const r = await valide(m.sam, fil, bloc)

        expect(r).toMatchObject({ issue: 'valide', replay: false, conclusion: true, bloc: { id: bloc, etat: 'valide' } })
        const { rows: cles } = await admin.query(
          `select private.ia_charge_de_la_ligne($1, n) as id from generate_series(1, 3) as n`, [bloc])
        const posees = await charges(m.f)
        expect(posees.map(c => [c.label, c.amount_cents, c.scope]).sort()).toEqual([
          ['Eau', 9000, 'shared'], ['Forfait mobile', 1000, 'seat'], ['Électricité', 6500, 'shared'],
        ].sort())
        expect(posees.map(c => c.id).sort()).toEqual(cles.map(c => c.id).sort())
        expect(r.bloc!.resultat).toMatchObject({ status: 'ok', charges: [
          { label: 'Électricité' }, { label: 'Eau', due_month: 2 }, { label: 'Forfait mobile', scope: 'seat' },
        ] })
        expect((await admin.query('select etat from public.ia_fil where id = $1', [fil])).rows[0].etat)
          .toBe('conclusion_due')
      })
    })

  it('une charge dite deux fois (le crédit auto, dans deux thèmes) ou déjà posée à l’identique n’est posée qu’une fois',
    async () => {
      await scenario(async () => {
        const m = await monde()
        await pose(m.lea, { label: 'Électricité' })
        const credit = { label: 'Crédit auto', code: 'car_loan', amount_cents: 25000 }
        const { fil, bloc } = await propose(m.f, m.sam,
          [ligne(), ligne({ ...credit, theme: 2 }), ligne({ ...credit, theme: 3 })])

        expect((await valide(m.sam, fil, bloc)).issue).toBe('valide')

        expect((await charges(m.f)).map(c => c.label).sort()).toEqual(['Crédit auto', 'Électricité'])
      })
    })

  it('rejouée, rend ce qui a été posé sans rien poser de nouveau', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, [ligne()])
      const premiere = await valide(m.sam, fil, bloc)

      const rejeu = await valide(m.sam, fil, bloc)

      expect(rejeu).toMatchObject({ issue: 'valide', replay: true, conclusion: false })
      expect(rejeu.bloc!.resultat).toEqual(premiere.bloc!.resultat)
      expect(await charges(m.f)).toHaveLength(1)
    })
  })

  it('abandonner ne pose rien', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, [ligne()])

      expect((await valide(m.sam, fil, bloc, { action: 'abandonner' })).issue).toBe('abandonne')
      expect(await charges(m.f)).toEqual([])
    })
  })
})

describe('les refus', () => {
  it('le même nom à un autre montant : `charges_refusees` à sa ligne, aucune ligne posée, le bloc attend', async () => {
    await scenario(async () => {
      const m = await monde()
      await pose(m.lea, { label: 'Eau', code: 'water', amount_cents: 8000, period: 'quarter', due_month: 2 })
      const { fil, bloc } = await propose(m.f, m.sam,
        [ligne(), ligne({ label: 'Eau', code: 'water', amount_cents: 9000, period: 'quarter', due_month: 2 })])

      expect(await valide(m.sam, fil, bloc)).toMatchObject({
        issue: 'charges_refusees', motif: 'charge_existe', ligne: 2, bloc: { id: bloc, version: 1, etat: 'attente' },
      })
      expect((await charges(m.f)).map(c => c.label)).toEqual(['Eau'])
      expect(await blocEnBase(bloc)).toMatchObject({ etat: 'attente', resultat: null })
    })
  })

  it('un budget posé : `budget_deja_pose`, rien de posé (une charge à deux y passe par une proposition)', async () => {
    await scenario(async () => {
      const m = await monde()
      await admin.query(`update public.budget_plan set state = 'posed', posed_at = now() where household_id = $1`, [m.f])
      const { fil, bloc } = await propose(m.f, m.sam, [ligne()])

      expect(await valide(m.sam, fil, bloc)).toMatchObject({ issue: 'charges_refusees', motif: 'budget_deja_pose' })
      expect(await charges(m.f)).toEqual([])
    })
  })

  it('sans budget : `sans_plan` ; une charge à soi sans place : `sans_place`', async () => {
    await scenario(async () => {
      const m = await monde({ avecBudget: false })
      const sansPlan = await propose(m.f, m.sam, [ligne()])
      expect(await valide(m.sam, sansPlan.fil, sansPlan.bloc)).toMatchObject({ issue: 'charges_refusees',
        motif: 'sans_plan', ligne: 1 })

      await admin.query('insert into public.budget_plan (household_id, author_id) values ($1, $2)', [m.f, m.sam])
      const sansPlace = await propose(m.f, m.lea, [ligne({ scope: 'mine', label: 'Salle de sport', code: 'gym' })])
      expect(await valide(m.lea, sansPlace.fil, sansPlace.bloc)).toMatchObject({ issue: 'charges_refusees',
        motif: 'sans_place', ligne: 1 })
      expect(await charges(m.f)).toEqual([])
    })
  })

  it('une ligne mal composée par le serveur lève et annule tout : aucune ligne posée, le bloc attend', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, [ligne(), ligne({ label: 'Gaz', code: 'gas', amount_cents: 0 })])

      const erreur = await refus(() => valide(m.sam, fil, bloc))

      expect([erreur.code, erreur.message]).toEqual(['P0001', 'ia_charges_refusees: montant_invalide (ligne 2)'])
      expect(await charges(m.f)).toEqual([])
      expect(await blocEnBase(bloc)).toMatchObject({ version: 1, etat: 'attente', resultat: null })
    })
  })
})

describe('deux sessions', () => {
  it('le verrou Budget du foyer d’abord : la validation l’attend sans tenir le fil', async () => {
    const [a, b, c] = await Promise.all([connexion(URL_PG_ADMIN), connexion(URL_PG_ADMIN), connexion(URL_PG_ADMIN)])
    try {
      await a.query('begin')
      const m = await monde({ client: a })
      const { fil, bloc } = await propose(m.f, m.sam, [ligne()], a)
      await a.query('commit')

      await a.query('begin')
      await a.query('select public.verrou_du_foyer($1)', [m.f])
      await b.query('begin')
      const validation = suivie(valide(m.sam, fil, bloc, { client: b }))
      await attends(300)
      expect(validation.fini).toBe(false)
      // Le fil est libre : un nouveau message passe pendant que la validation attend le foyer.
      await c.query('begin')
      await c.query(`select set_config('popote.maintenant', $1, true)`, [T])
      await c.query('set local role popote_api')
      const tour = randomUUID()
      const message = suivie(c.query('select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
        [m.f, m.sam, fil, tour, empreinte(tour), 'Et le gaz ?']))
      await attends(300)
      expect(message.fini).toBe(true)
      await c.query('rollback')
      await a.query('commit')

      expect((await validation.p).issue).toBe('valide')
      await b.query('commit')
      expect(await charges(m.f)).toHaveLength(1)
    } finally {
      for (const client of [a, b, c]) {
        await client.query('rollback').catch(() => undefined)
        await client.end()
      }
    }
  })
})
