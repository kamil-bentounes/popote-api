/**
 * Ce qu'il reste au maillon qui répond en mode réduit (`public.ia_reste_du_maillon`, migration 0328).
 *
 * Chaque cas pose sa chaîne et ses compteurs dans une transaction défaite à la fin, puis lit comme la personne
 * (`authenticated`) : rien ne reste sur la pile locale, qui sert à d'autres bancs. Les maillons ont des noms à eux
 * (`…/essai-…`) ; le palier `cloudflare` est remis comme il était par le `rollback`.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

// Un mercredi soir à Paris (UTC+1) : le jour de Groq finit à minuit UTC, celui de Gemini à minuit du Pacifique.
const SOIR = '2027-03-10T19:00:00+01:00'
const TACHE = 'repondre_directe'

const essai = randomUUID().slice(0, 8)
const GROQ = `groq/essai-${essai}`
const CLOUDFLARE = `cloudflare/essai-${essai}`
const GEMINI = `gemini_gratuit/essai-${essai}`

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

async function membre(): Promise<string> {
  const personne = randomUUID()
  const foyer = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [personne, `${personne.slice(0, 12)}@test.local`])
  comptes.push(personne)
  await admin.query('insert into public.household (id, name) values ($1, $2)', [foyer, `reste-${foyer.slice(0, 8)}`])
  foyers.push(foyer)
  await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [personne, foyer, `sam-${personne.slice(0, 6)}`])
  return personne
}

const chaine = (...maillons: { maillon: string; unites?: Record<string, number> }[]) => `
  delete from public.ia_chaine_maillon where tache = '${TACHE}';
  insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, variante, pire_cas_microusd, selectionnable,
    reduit, pire_cas_unites, lignes_requises, lignes_sante) values ${maillons.map((m, index) =>
    `('${TACHE}', ${index + 1}, '${m.maillon}', 'reduit', null, 0, true, true, '${
      JSON.stringify(m.unites ?? { requests: 1 })}', '{}', '{}')`).join(', ')};`

const limite = (maillon: string, unite: string, fenetre: string, plafond: number) => `
  insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond) values ('${maillon}', '${unite}', '${fenetre}', ${plafond})
  on conflict (maillon, unite, fenetre) do update set plafond = excluded.plafond;`

const tenu = (maillon: string, unite: string, consomme: number, reserve = 0) => `
  insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, consomme, reserve, plafond)
  select '${maillon}', '${unite}', 'day', f.debut, ${consomme}, ${reserve}, l.plafond
    from private.ia_maillon_fenetre('${maillon}', 'day', '${SOIR}') f
    join public.ia_maillon_limite l on (l.maillon, l.unite, l.fenetre) = ('${maillon}', '${unite}', 'day')
  on conflict (maillon, unite, fenetre, debut) do update set consomme = excluded.consomme, reserve = excluded.reserve;`

type Reste = { reste: string; jusqu_a: Date }

/** Pose le décor en superutilisateur, puis lit comme `qui` (`authenticated`), à `SOIR`. */
async function lis(qui: string | null, decor: string, maillon: string, tache = TACHE): Promise<Reste[]> {
  await admin.query('begin')
  try {
    await admin.query(decor)
    await admin.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), SOIR])
    await admin.query('set local role authenticated')
    return (await admin.query('select * from public.ia_reste_du_maillon($1, $2)', [tache, maillon])).rows
  } finally {
    await admin.query('rollback')
  }
}

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('le reste du maillon servi', () => {
  it('compte les réponses que sa fenêtre du jour tient encore, le réservé compris, jusqu’à sa fin', async () => {
    const sam = await membre()
    const decor = chaine({ maillon: GROQ }) + limite(GROQ, 'requests', 'day', 10) + tenu(GROQ, 'requests', 3, 1)
    expect(await lis(sam, decor, GROQ)).toEqual([{ reste: '6', jusqu_a: new Date('2027-03-11T00:00:00Z') }])
  })

  it('prend la fenêtre qui en tient le moins, celle du palier comprise, au pire cas de la tâche', async () => {
    const sam = await membre()
    const decor = chaine({ maillon: CLOUDFLARE, unites: { requests: 1, neurons: 20 } })
      + limite(CLOUDFLARE, 'requests', 'day', 10) + limite('cloudflare', 'neurons', 'day', 100)
      + tenu('cloudflare', 'neurons', 41)
    expect(await lis(sam, decor, CLOUDFLARE)).toEqual([{ reste: '2', jusqu_a: new Date('2027-03-11T00:00:00Z') }])
  })

  it('finit à l’heure du fournisseur : le jour de Gemini s’arrête à minuit du Pacifique', async () => {
    const sam = await membre()
    const decor = chaine({ maillon: GEMINI }) + limite(GEMINI, 'requests', 'day', 5)
    expect(await lis(sam, decor, GEMINI)).toEqual([{ reste: '5', jusqu_a: new Date('2027-03-11T08:00:00Z') }])
  })

  it('une fenêtre dépassée rend zéro, jamais un reste négatif', async () => {
    const sam = await membre()
    const decor = chaine({ maillon: GROQ }) + limite(GROQ, 'requests', 'day', 4) + tenu(GROQ, 'requests', 3, 2)
    expect(await lis(sam, decor, GROQ)).toEqual([{ reste: '0', jusqu_a: new Date('2027-03-11T00:00:00Z') }])
  })

  it('rien quand aucune fenêtre d’un jour ne le borne : le reste ne se devine pas', async () => {
    const sam = await membre()
    expect(await lis(sam, chaine({ maillon: GROQ }) + limite(GROQ, 'requests', 'minute', 30), GROQ)).toEqual([])
  })

  it('rien pour un maillon que la chaîne de la tâche ne porte pas', async () => {
    const sam = await membre()
    const decor = chaine({ maillon: GROQ }) + limite(GEMINI, 'requests', 'day', 5)
    expect(await lis(sam, decor, GEMINI)).toEqual([])
    expect(await lis(sam, decor + limite(GROQ, 'requests', 'day', 5), GROQ, 'une_autre_tache')).toEqual([])
  })

  it('rien pour qui n’a pas de session ou pas de foyer', async () => {
    const decor = chaine({ maillon: GROQ }) + limite(GROQ, 'requests', 'day', 10)
    expect(await lis(null, decor, GROQ)).toEqual([])
    const sansFoyer = randomUUID()
    expect(await lis(sansFoyer, decor, GROQ)).toEqual([])
  })

  it.each(['anon', 'service_role', 'popote_api', 'popote_internal'])('%s ne l’exécute pas', async (role) => {
    await admin.query('begin')
    try {
      await admin.query(`set local role ${role}`)
      await expect(admin.query(`select * from public.ia_reste_du_maillon('${TACHE}', '${GROQ}')`))
        .rejects.toMatchObject({ code: '42501' })
    } finally {
      await admin.query('rollback')
    }
  })
})
