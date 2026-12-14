/**
 * « Ce n'est pas ça » (migration 0561) : le retour d'une personne sur une réponse de Popote.
 *
 * Le retour ne porte aucun texte : sa cause, et le nœud et le maillon que la base retrouve dans le chemin du tour.
 * La phrase et la réponse ne sont copiées, déjà masquées par l'API, que si la personne dit oui ; elles partent quand
 * elle retire son accord, quand son fil s'efface, à 30 jours, et avec elle. La route, le masquage et le parcours de
 * toute la base sont prouvés dans `tests/authz/test_ia_retours.py`, l'export de ses droits dans
 * `tests/integration/ia/test_export.py`, la purge (preuve de `domain/retention.py`) dans `test_ia_retours.py`.
 *
 * Chaque scénario joue dans une transaction annulée, à des instants de 2030 : la pile locale sert à d'autres bancs.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

const ROLES = ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']
const NOTE = 'private.ia_note_un_retour(uuid, uuid, uuid, uuid, text, boolean, text, text)'
const PURGE = 'private.ia_purge_les_retours()'
const EXPORT = 'public.mon_export_assistant_retours(timestamptz, uuid, integer)'
const INDEX = 'public.mon_export_assistant_index()'
const T = '2030-03-04T10:00:00Z'
const JOUR = 24 * 60 * 60_000

const plus = (ms: number, depuis = T): string => new Date(Date.parse(depuis) + ms).toISOString()

type Acteur = (instant: string, requete: string, parametres?: unknown[]) => Promise<pg.QueryResult>
const comme = (role: string | null): Acteur => async (instant, requete, parametres = []) => {
  await admin.query(`select set_config('popote.maintenant', $1, true)`, [instant])
  if (role) await admin.query(`set local role ${role}`)
  const resultat = await admin.query(requete, parametres)
  await admin.query('reset role')
  return resultat
}
const api = comme('popote_api')
const proprietaire = comme(null)

async function scenario(corps: () => Promise<void>): Promise<void> {
  await admin.query('begin')
  try {
    await corps()
  } finally {
    await admin.query('rollback')
  }
}

async function refus(essai: () => Promise<unknown>): Promise<{ code: string }> {
  await admin.query('savepoint refus')
  try {
    await essai()
  } catch (erreur) {
    await admin.query('rollback to savepoint refus')
    return erreur as { code: string }
  }
  throw new Error('aucun refus')
}

async function foyer(): Promise<string> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `retours-${id.slice(0, 8)}`])
  foyers.push(id)
  return id
}

async function personne(foyerId: string): Promise<string> {
  const id = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `retours-${id.slice(0, 6)}`])
  return id
}

type Tour = { foyer: string, personne: string, fil: string, tour: string }

/** Un tour ouvert par l'API dans un fil neuf de la personne ; fini avec sa réponse, sauf `fini: false`. */
async function tour(f: string, p: string, { fini = true, instant = T } = {}): Promise<Tour> {
  const fil = (await api(instant, 'select private.ia_cree_le_fil($1, $2) as id', [f, p])).rows[0].id
  const id = randomUUID()
  const { jeton } = (await api(instant, 'select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
    [f, p, fil, id, randomUUID().replaceAll('-', '').repeat(2), 'Combien de calories dans ma soupe ?'])).rows[0]
  if (fini) {
    await api(instant, 'select private.ia_ferme_le_tour($1, $2, $3, $4, $5, $6, $7, $8, $9)',
      [f, p, fil, jeton, id, 'fini', 'repondu', JSON.stringify({ segments: [{ t: 'txt', v: '120 kcal' }] }),
        randomUUID()])
  }
  return { foyer: f, personne: p, fil, tour: id }
}

type Issue = { issue: string, phrase_gardee: boolean }

const note = async (t: Tour, cause: string, accord: boolean, phrase: string | null = null,
  reponse: string | null = null, { personne = t.personne, instant = T } = {}): Promise<Issue> =>
  (await api(instant, `select * from private.ia_note_un_retour(p_foyer => $1, p_personne => $2, p_fil => $3,
     p_tour => $4, p_cause => $5, p_accord => $6, p_phrase => $7, p_reponse => $8)`,
  [t.foyer, personne, t.fil, t.tour, cause, accord, phrase, reponse])).rows[0]

const pas = (t: Tour, graphe: string, noeud: string, premierMot: number | null, instant: string) =>
  api(instant, 'select private.ia_trace_le_pas($1, $2, $3, 10, $4, 0)', [t.tour, graphe, noeud, premierMot])

const appel = (t: Tour, graphe: string, noeud: string, maillon: string | null, instant: string) =>
  api(instant,
    `select private.ia_trace_appel(
       p_personne => $1, p_graphe => $2, p_noeud => $3, p_tache => 'repondre_directe',
       p_maillon_demande => 'groq_gratuit/llama-4', p_maillon_servi => $4, p_fournisseur => $5, p_mode => 'normal',
       p_cache => false, p_tentatives => 1, p_motif => null, p_jetons_entree => 10, p_jetons_cache => 0,
       p_jetons_sortie => 10, p_jetons_reflexion => 0, p_reserve_microusd => 100, p_cout_microusd => 40,
       p_cout_vise_microusd => 50, p_duree_ms => 300, p_issue => $6, p_tour => $7)`,
    [t.personne, graphe, noeud, maillon, maillon && 'groq', maillon ? 'ok' : 'panne', t.tour])

const retours = async (p: string) => (await admin.query(
  `select r.fil_id, r.tour_id, r.noeud, r.maillon, r.cause, r.accord, r.cree_le, r.modifie_le
     from public.ia_retour r where r.person_id = $1 order by r.cree_le`, [p])).rows

const phrases = async (t: Tour) => (await admin.query(
  'select phrase, reponse from public.ia_retour_phrase where fil_id = $1 and tour_id = $2', [t.fil, t.tour])).rows

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les droits', () => {
  it.each(['public.ia_retour', 'public.ia_retour_phrase'])('%s : RLS forcée, aucun droit à aucun rôle', async table => {
    const { rows } = await admin.query(
      'select relrowsecurity and relforcerowsecurity as forcee from pg_class where oid = $1::regclass', [table])
    expect(rows[0].forcee).toBe(true)
    for (const role of ROLES) {
      for (const privilege of ['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']) {
        const { rows: droit } = await admin.query('select has_table_privilege($1, $2, $3) as ok',
          [role, table, privilege])
        expect([role, privilege, droit[0].ok]).toEqual([role, privilege, false])
      }
    }
  })

  it('`popote_api` seul note un retour ; personne ne purge ; `authenticated` seul exporte', async () => {
    const ouvertes: Record<string, string> = { [NOTE]: 'popote_api', [EXPORT]: 'authenticated',
      [INDEX]: 'authenticated' }
    for (const fonction of [NOTE, PURGE, EXPORT, INDEX]) {
      for (const role of ROLES) {
        const { rows } = await admin.query(`select has_function_privilege($1, $2, 'execute') as ok`, [role, fonction])
        expect([fonction, role, rows[0].ok]).toEqual([fonction, role, ouvertes[fonction] === role])
      }
    }
  })

  it('le retour n’a aucune colonne de texte libre : la phrase n’a sa place que dans `ia_retour_phrase`', async () => {
    const { rows } = await admin.query(
      `select attname from pg_attribute where attrelid = 'public.ia_retour'::regclass and attnum > 0
          and not attisdropped order by attnum`)
    expect(rows.map(r => r.attname)).toEqual(['id', 'fil_id', 'tour_id', 'person_id', 'noeud', 'maillon', 'cause',
      'accord', 'cree_le', 'modifie_le'])
  })
})

describe('noter un retour', () => {
  it('sans accord : la cause, le nœud qui a répondu et le dernier maillon servi ; aucune phrase', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const t = await tour(f, sam)
      await appel(t, 'fil', 'aiguillage', 'groq_gratuit/llama-4', plus(1_000))
      await pas(t, 'fil', 'aiguillage', null, plus(1_100))
      await appel(t, 'repondre', 'appeler_modele', 'mistral_payant/mistral-small', plus(2_000))
      await appel(t, 'repondre', 'appeler_modele', null, plus(2_500))
      await pas(t, 'repondre', 'appeler_modele', null, plus(3_000))
      await pas(t, 'fil', 'repondre', 900, plus(3_100))
      await pas(t, 'fil', 'conclure_tour', null, plus(3_200))

      expect(await note(t, 'mauvais_chiffre', false, 'ignorée sans accord', 'ignorée aussi', { instant: plus(JOUR) }))
        .toEqual({ issue: 'note', phrase_gardee: false })

      const [retour] = await retours(sam)
      expect(retour).toMatchObject({ fil_id: t.fil, tour_id: t.tour, noeud: 'repondre',
        maillon: 'mistral_payant/mistral-small', cause: 'mauvais_chiffre', accord: false })
      expect(retour.cree_le.toISOString()).toBe(plus(JOUR))
      expect(await phrases(t)).toEqual([])
    })
  })

  it('un tour sans chemin tracé garde sa cause, sans nœud ni maillon', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const t = await tour(f, sam)
      await note(t, 'autre', false)
      expect(await retours(sam)).toMatchObject([{ noeud: null, maillon: null, cause: 'autre' }])
    })
  })

  it('avec accord, la phrase et la réponse ; les noter de nouveau change la cause, pas la ligne', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const t = await tour(f, sam)
      expect(await note(t, 'mauvais_ecran', true, 'Combien pour ⟦n1⟧ ?', '120 kcal'))
        .toEqual({ issue: 'note', phrase_gardee: true })
      expect(await note(t, 'pas_ce_que_j_ai_dit', true, 'une autre copie', 'ignorée', { instant: plus(60_000) }))
        .toEqual({ issue: 'note', phrase_gardee: true })

      const [retour] = await retours(sam)
      expect(retour).toMatchObject({ cause: 'pas_ce_que_j_ai_dit', accord: true })
      expect([retour.cree_le.toISOString(), retour.modifie_le.toISOString()]).toEqual([plus(0), plus(60_000)])
      expect(await phrases(t)).toEqual([{ phrase: 'Combien pour ⟦n1⟧ ?', reponse: '120 kcal' }])
    })
  })

  it('retirer l’accord efface la phrase gardée ; le retour reste', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const t = await tour(f, sam)
      await note(t, 'mauvais_chiffre', true, 'Combien ?', '120 kcal')
      expect(await note(t, 'mauvais_chiffre', false)).toEqual({ issue: 'note', phrase_gardee: false })
      expect(await phrases(t)).toEqual([])
      expect(await retours(sam)).toMatchObject([{ accord: false }])
    })
  })

  it('l’accord sans phrase (le message a déjà passé ses deux jours) ne garde rien de plus', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const t = await tour(f, sam)
      expect(await note(t, 'autre', true)).toEqual({ issue: 'note', phrase_gardee: false })
      expect(await phrases(t)).toEqual([])
      await note(t, 'autre', true, 'Combien ?', '120 kcal')
      expect(await note(t, 'mauvais_chiffre', true)).toEqual({ issue: 'note', phrase_gardee: true })
      expect(await phrases(t)).toHaveLength(1)
    })
  })

  it('une phrase sans sa réponse est refusée', async () => {
    await scenario(async () => {
      const f = await foyer()
      const t = await tour(f, await personne(f))
      expect((await refus(() => note(t, 'autre', true, 'Combien ?', null))).code).toBe('22023')
    })
  })

  it.each([
    ['le tour de l’autre membre', async (f: string, sam: string) => tour(f, sam)],
    ['un tour encore en cours', async (f: string, _sam: string, lea: string) => tour(f, lea, { fini: false })],
    ['un tour inconnu', async (f: string, _sam: string, lea: string) => ({ ...await tour(f, lea),
      tour: randomUUID() })],
    ['le bon tour sous un autre fil', async (f: string, _sam: string, lea: string) => ({ ...await tour(f, lea),
      fil: (await tour(f, lea)).fil })],
  ])('%s : `reponse_introuvable`, rien n’est écrit', async (_nom, vise) => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const t = await vise(f, sam, lea)
      expect(await note(t, 'autre', true, 'Combien ?', '120 kcal', { personne: lea }))
        .toEqual({ issue: 'reponse_introuvable', phrase_gardee: false })
      expect([...await retours(sam), ...await retours(lea)]).toEqual([])
    })
  })

  it('une personne d’un autre foyer est refusée', async () => {
    await scenario(async () => {
      const f = await foyer()
      const t = await tour(f, await personne(f))
      const ailleurs = await personne(await foyer())
      expect((await refus(() => note(t, 'autre', false, null, null, { personne: ailleurs }))).code).toBe('22023')
    })
  })

  it('une cause hors de la liste est refusée', async () => {
    await scenario(async () => {
      const f = await foyer()
      const t = await tour(f, await personne(f))
      expect((await refus(() => note(t, 'trop_lent', false))).code).toBe('23514')
    })
  })
})

describe('ce qui efface', () => {
  it('le fil effacé emporte la phrase, pas le retour', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const t = await tour(f, sam)
      await note(t, 'mauvais_chiffre', true, 'Combien ?', '120 kcal')
      await proprietaire(T, 'select private.ia_efface_les_fils($1)', [[t.fil]])
      expect(await phrases(t)).toEqual([])
      expect(await retours(sam)).toMatchObject([{ cause: 'mauvais_chiffre', accord: true }])
    })
  })

  it('Léa part : ses retours et ses phrases disparaissent, ceux de Sam restent', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const deSam = await tour(f, sam)
      const deLea = await tour(f, lea)
      await note(deSam, 'autre', true, 'Combien ?', '120 kcal')
      await note(deLea, 'autre', true, 'Combien ?', '120 kcal')

      await proprietaire(T, 'select private.efface_l_ia_de($1)', [lea])

      expect([await retours(lea), await phrases(deLea)]).toEqual([[], []])
      expect([(await retours(sam)).length, (await phrases(deSam)).length]).toEqual([1, 1])
    })
  })
})
