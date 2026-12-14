/**
 * La trace des appels de l'assistant (migration 0311).
 *
 * Une ligne par appel du routeur, et rien qu'un texte libre puisse porter : la liste des colonnes est fermée,
 * chaque texte suit le motif d'un identifiant. Les droits, le départ, la purge et les deux vues se prouvent ici.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { attends, connexion, suivie, URL_PG_ADMIN } from './helpers/pg'

const TRACE = 'private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, '
  + 'integer, integer, integer, integer, bigint, bigint, bigint, integer, text)'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []
const ouvertes: pg.Client[] = []

async function personne(): Promise<string> {
  const foyerId = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [foyerId, `trace-${foyerId.slice(0, 8)}`])
  foyers.push(foyerId)
  const id = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `trace-${id.slice(0, 6)}`])
  return id
}

/** Un graphe à soi : les vues comptent toutes les lignes, chaque test ne lit que les siennes. */
const grapheNeuf = () => `essai_${randomUUID().replaceAll('-', '').slice(0, 16)}`

type Appel = {
  personne: string | null
  graphe: string
  noeud: string
  tache: string
  maillon_demande: string
  maillon_servi: string | null
  fournisseur: string | null
  mode: string
  cache: boolean
  tentatives: number
  motif: string | null
  jetons_entree: number
  jetons_cache: number
  jetons_sortie: number
  jetons_reflexion: number
  reserve_microusd: number
  cout_microusd: number
  cout_vise_microusd: number
  duree_ms: number
  issue: string
}

const appel = (graphe: string, ecarts: Partial<Appel> = {}): Appel => ({
  personne: null,
  graphe,
  noeud: 'repondre',
  tache: 'repondre_directe',
  maillon_demande: 'gemini_payant/gemini-3.5-flash-lite',
  maillon_servi: 'gemini_payant/gemini-3.5-flash-lite',
  fournisseur: 'gemini',
  mode: 'normal',
  cache: false,
  tentatives: 1,
  motif: null,
  jetons_entree: 1_200,
  jetons_cache: 800,
  jetons_sortie: 150,
  jetons_reflexion: 40,
  reserve_microusd: 900,
  cout_microusd: 420,
  cout_vise_microusd: 500,
  duree_ms: 1_830,
  issue: 'ok',
  ...ecarts,
})

/** L'appel tel que l'API l'écrit : le rôle `popote_api`, par la seule fonction qui lui est ouverte. */
async function trace(a: Appel, maintenant?: string): Promise<void> {
  const c = await connexion(URL_PG_ADMIN)
  ouvertes.push(c)
  await c.query('begin')
  try {
    if (maintenant) await c.query(`select set_config('popote.maintenant', $1, true)`, [maintenant])
    await c.query('set local role popote_api')
    await c.query(
      `select private.ia_trace_appel(
         p_personne => $1, p_graphe => $2, p_noeud => $3, p_tache => $4, p_maillon_demande => $5,
         p_maillon_servi => $6, p_fournisseur => $7, p_mode => $8, p_cache => $9, p_tentatives => $10,
         p_motif => $11, p_jetons_entree => $12, p_jetons_cache => $13, p_jetons_sortie => $14,
         p_jetons_reflexion => $15, p_reserve_microusd => $16, p_cout_microusd => $17,
         p_cout_vise_microusd => $18, p_duree_ms => $19, p_issue => $20)`,
      [a.personne, a.graphe, a.noeud, a.tache, a.maillon_demande, a.maillon_servi, a.fournisseur, a.mode, a.cache,
        a.tentatives, a.motif, a.jetons_entree, a.jetons_cache, a.jetons_sortie, a.jetons_reflexion,
        a.reserve_microusd, a.cout_microusd, a.cout_vise_microusd, a.duree_ms, a.issue])
    await c.query('commit')
  } catch (erreur) {
    await c.query('rollback')
    throw erreur
  }
}

/** Un appel passé, posé tel quel : les vues et la purge se lisent sur un jeu fixe. */
async function passe(cree_le: string, a: Appel): Promise<void> {
  await admin.query(
    `insert into public.ia_appel (cree_le, person_id, graphe, noeud, tache, maillon_demande, maillon_servi,
       fournisseur, mode, cache, tentatives, motif, jetons_entree, jetons_cache, jetons_sortie, jetons_reflexion,
       reserve_microusd, cout_microusd, cout_vise_microusd, duree_ms, issue)
     values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21)`,
    [cree_le, a.personne, a.graphe, a.noeud, a.tache, a.maillon_demande, a.maillon_servi, a.fournisseur, a.mode,
      a.cache, a.tentatives, a.motif, a.jetons_entree, a.jetons_cache, a.jetons_sortie, a.jetons_reflexion,
      a.reserve_microusd, a.cout_microusd, a.cout_vise_microusd, a.duree_ms, a.issue])
}

async function lignes(graphe: string) {
  const { rows } = await admin.query('select * from public.ia_appel where graphe = $1 order by cree_le', [graphe])
  return rows
}

beforeAll(async () => {
  admin = await connexion()
})

afterEach(async () => {
  await Promise.all(ouvertes.splice(0).map(c => c.end().catch(() => {})))
})

afterAll(async () => {
  await admin.query(`delete from public.ia_appel where graphe like 'essai\\_%'`)
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les droits', () => {
  it.each(['authenticated', 'anon', 'service_role', 'popote_internal'])('%s n’écrit aucune trace', async role => {
    const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', [role, TRACE, 'execute'])
    expect(rows[0].peut).toBe(false)
  })

  it('popote_api écrit une trace, mais n’efface ni ne purge rien', async () => {
    const peut = async (fonction: string) => (await admin.query(
      'select has_function_privilege($1, $2, $3) as peut', ['popote_api', fonction, 'execute'])).rows[0].peut
    expect(await peut(TRACE)).toBe(true)
    expect(await peut('private.efface_ia_appel(uuid)')).toBe(false)
    expect(await peut('private.ia_appel_purge()')).toBe(false)
  })

  it.each(['authenticated', 'anon', 'service_role', 'popote_api', 'popote_internal'])(
    '%s ne lit ni n’écrit la table ni ses vues', async role => {
      for (const relation of ['public.ia_appel', 'public.ia_cout_par_noeud', 'public.ia_repli_total']) {
        for (const droit of ['select', 'insert', 'update', 'delete']) {
          const { rows } = await admin.query('select has_table_privilege($1, $2, $3) as peut', [role, relation, droit])
          expect(rows[0].peut, `${role} ${droit} ${relation}`).toBe(false)
        }
      }
    })

  it('les vues lisent avec les droits de qui les lit, pas de leur propriétaire', async () => {
    const { rows } = await admin.query(
      `select c.relname from pg_class c
        where c.oid in ('public.ia_cout_par_noeud'::regclass, 'public.ia_repli_total'::regclass)
          and 'security_invoker=true' = any(c.reloptions)`)
    expect(rows.map(r => r.relname).sort()).toEqual(['ia_cout_par_noeud', 'ia_repli_total'])
  })
})

describe('aucun contenu', () => {
  it('la liste des colonnes est fermée : une colonne de plus fait échouer ce test', async () => {
    const { rows } = await admin.query(
      `select column_name, data_type from information_schema.columns
        where table_schema = 'public' and table_name = 'ia_appel' order by ordinal_position`)
    expect(rows.map(r => `${r.column_name} ${r.data_type}`)).toEqual([
      'id uuid',
      'cree_le timestamp with time zone',
      'person_id uuid',
      'graphe text',
      'noeud text',
      'tache text',
      'maillon_demande text',
      'maillon_servi text',
      'palier text',
      'fournisseur text',
      'mode text',
      'cache boolean',
      'tentatives smallint',
      'motif text',
      'jetons_entree integer',
      'jetons_cache integer',
      'jetons_sortie integer',
      'jetons_reflexion integer',
      'reserve_microusd bigint',
      'cout_microusd bigint',
      'cout_vise_microusd bigint',
      'duree_ms integer',
      'issue text',
      'tour_id uuid',
    ])
  })

  it.each([
    ['graphe', 'Sam est allergique aux noix'],
    ['noeud', 'repondre: Sam'],
    ['tache', 'REPONDRE'],
    ['motif', 'le modèle a dit « non »'],
    ['issue', 'erreur 500 : quota dépassé pour Léa'],
    ['fournisseur', 'gemini payant'],
    ['maillon_demande', 'gemini_payant/ce que Sam a demandé'],
    ['maillon_servi', 'gemini-3.5-flash-lite'],
    ['noeud', `a${'b'.repeat(63)}`],
  ])('un texte libre dans « %s » est refusé', async (champ, valeur) => {
    await expect(trace(appel(grapheNeuf(), { [champ]: valeur }))).rejects.toMatchObject({ code: '23514' })
  })

  it('un maillon de Cloudflare, avec son @ et ses barres, est un identifiant', async () => {
    const graphe = grapheNeuf()
    await trace(appel(graphe, { maillon_servi: 'cloudflare/@cf/qwen/qwen3.8-27b', fournisseur: 'cloudflare' }))
    expect((await lignes(graphe))[0].palier).toBe('cloudflare')
  })

  it.each(['repos', 'reduit', ''])('le mode « %s » n’existe pas', async mode => {
    await expect(trace(appel(grapheNeuf(), { mode }))).rejects.toMatchObject({ code: '23514' })
  })

  it.each([
    ['tentatives', -1], ['tentatives', 4], ['jetons_entree', -1], ['jetons_cache', -1], ['jetons_sortie', -1],
    ['jetons_reflexion', -1], ['reserve_microusd', -1], ['cout_microusd', -1], ['cout_vise_microusd', -1],
    ['duree_ms', -1],
  ])('« %s » à %i est refusé', async (champ, valeur) => {
    await expect(trace(appel(grapheNeuf(), { [champ]: valeur }))).rejects.toMatchObject({ code: '23514' })
  })

  it('un maillon servi a son fournisseur, et un appel sans maillon servi n’en a pas', async () => {
    await expect(trace(appel(grapheNeuf(), { fournisseur: null }))).rejects.toMatchObject({ code: '23514' })
    await expect(trace(appel(grapheNeuf(), { maillon_servi: null }))).rejects.toMatchObject({ code: '23514' })
  })
})

describe('une ligne par appel', () => {
  it('écrit ce que le routeur a vu, à l’heure de la base', async () => {
    const sam = await personne()
    const graphe = grapheNeuf()
    await trace(appel(graphe, { personne: sam, motif: 'transitoire', tentatives: 2,
      maillon_demande: 'groq/qwen/qwen3.8-27b' }), '2027-03-10T09:15:00Z')

    const [ligne, ...autres] = await lignes(graphe)
    expect(autres).toEqual([])
    expect(ligne).toMatchObject({
      person_id: sam, noeud: 'repondre', tache: 'repondre_directe', maillon_demande: 'groq/qwen/qwen3.8-27b',
      maillon_servi: 'gemini_payant/gemini-3.5-flash-lite', palier: 'gemini_payant', fournisseur: 'gemini',
      mode: 'normal', cache: false, tentatives: 2, motif: 'transitoire', jetons_entree: 1_200, jetons_cache: 800,
      jetons_sortie: 150, jetons_reflexion: 40, reserve_microusd: '900', cout_microusd: '420',
      cout_vise_microusd: '500', duree_ms: 1_830, issue: 'ok',
    })
    expect(ligne.cree_le.toISOString()).toBe('2027-03-10T09:15:00.000Z')
  })

  it('un appel resté sans réponse n’a ni maillon servi, ni palier, ni fournisseur', async () => {
    const graphe = grapheNeuf()
    await trace(appel(graphe, { maillon_servi: null, fournisseur: null, mode: 'rest', tentatives: 0,
      motif: 'epuise', jetons_entree: 0, jetons_cache: 0, jetons_sortie: 0, jetons_reflexion: 0,
      reserve_microusd: 0, cout_microusd: 0, issue: 'indisponible' }))
    expect((await lignes(graphe))[0]).toMatchObject({ maillon_servi: null, palier: null, fournisseur: null })
  })

  it('une personne qui n’existe plus est tracée sans personne : la trace ne fait pas échouer l’appel', async () => {
    const graphe = grapheNeuf()
    await trace(appel(graphe, { personne: randomUUID() }))
    expect((await lignes(graphe))[0].person_id).toBeNull()
  })

  it('une suppression du compte en cours fait attendre la trace, qui s’écrit ensuite sans personne', async () => {
    const sam = await personne()
    const graphe = grapheNeuf()
    const supprimant = await connexion()
    ouvertes.push(supprimant)
    await supprimant.query('begin')
    await supprimant.query('delete from auth.users where id = $1', [sam])

    const ecrite = suivie(trace(appel(graphe, { personne: sam })).then(() => null, (e: Error) => e))
    await attends(300)
    expect(ecrite.fini).toBe(false)
    await supprimant.query('commit')

    expect(await ecrite.p).toBeNull()
    expect((await lignes(graphe)).map(l => l.person_id)).toEqual([null])
  })
})

describe('le départ', () => {
  it('efface_ia_appel détache la personne de ses traces, et laisse celles des autres', async () => {
    const sam = await personne()
    const lea = await personne()
    const graphe = grapheNeuf()
    await trace(appel(graphe, { personne: sam }))
    await trace(appel(graphe, { personne: lea }))

    await admin.query('select private.efface_ia_appel($1)', [sam])

    const personnes = (await lignes(graphe)).map(l => l.person_id)
    expect(personnes.filter(p => p === null)).toHaveLength(1)
    expect(personnes).toContain(lea)
  })

  it('la suppression du compte détache aussi ses traces, qui restent comptées', async () => {
    const sam = await personne()
    const graphe = grapheNeuf()
    await trace(appel(graphe, { personne: sam }))

    await admin.query('delete from auth.users where id = $1', [sam])

    expect(await lignes(graphe)).toMatchObject([{ person_id: null, cout_microusd: '420' }])
  })
})

describe('la purge', () => {
  it('efface les traces de plus de 90 jours, et rien de plus récent', async () => {
    const graphe = grapheNeuf()
    await admin.query(`select set_config('popote.maintenant', '2027-06-30T12:00:00Z', false)`)
    try {
      await passe('2027-04-01T11:59:00Z', appel(graphe, { noeud: 'vieux' }))
      await passe('2027-04-01T12:01:00Z', appel(graphe, { noeud: 'recent' }))

      await admin.query('select private.ia_appel_purge()')
    } finally {
      await admin.query(`select set_config('popote.maintenant', '', false)`)
    }

    expect((await lignes(graphe)).map(l => l.noeud)).toEqual(['recent'])
  })
})

describe('les vues', () => {
  it('ia_cout_par_noeud somme et moyenne par jour de 6 h, et compte les coûts au-delà de leur réserve', async () => {
    const graphe = grapheNeuf()
    // 05:30 à Paris le 10/03 : encore le jour du 09/03.
    await passe('2027-03-10T04:30:00Z', appel(graphe, { cout_microusd: 100, cout_vise_microusd: 300 }))
    await passe('2027-03-10T05:30:00Z', appel(graphe, { cout_microusd: 200, cout_vise_microusd: 300 }))
    await passe('2027-03-10T18:00:00Z', appel(graphe, { cout_microusd: 1_000, reserve_microusd: 900,
      cout_vise_microusd: 600 }))
    await passe('2027-03-10T18:05:00Z', appel(graphe, { tache: 'resumer', noeud: 'resumer', cout_microusd: 7,
      cout_vise_microusd: 9 }))

    const { rows } = await admin.query(
      `select jour::text, noeud, tache, appels, cout_microusd, cout_moyen_microusd, cout_vise_moyen_microusd,
              au_dela_de_la_reserve
         from public.ia_cout_par_noeud where graphe = $1 order by jour, tache`, [graphe])
    expect(rows).toEqual([
      { jour: '2027-03-09', noeud: 'repondre', tache: 'repondre_directe', appels: 1, cout_microusd: '100',
        cout_moyen_microusd: '100', cout_vise_moyen_microusd: '300', au_dela_de_la_reserve: 0 },
      { jour: '2027-03-10', noeud: 'repondre', tache: 'repondre_directe', appels: 2, cout_microusd: '1200',
        cout_moyen_microusd: '600', cout_vise_moyen_microusd: '450', au_dela_de_la_reserve: 1 },
      { jour: '2027-03-10', noeud: 'resumer', tache: 'resumer', appels: 1, cout_microusd: '7',
        cout_moyen_microusd: '7', cout_vise_moyen_microusd: '9', au_dela_de_la_reserve: 0 },
    ])
  })

  it('ia_repli_total compte les replis par tâche et par motif, et ignore les appels sans repli', async () => {
    const graphe = grapheNeuf()
    const tache = `t_${graphe}`
    await passe('2027-03-10T10:00:00Z', appel(graphe, { tache, motif: 'transitoire' }))
    await passe('2027-03-10T10:01:00Z', appel(graphe, { tache, motif: 'transitoire' }))
    await passe('2027-03-10T10:02:00Z', appel(graphe, { tache, motif: 'escalade' }))
    await passe('2027-03-10T10:03:00Z', appel(graphe, { tache }))

    const { rows } = await admin.query(
      'select motif, total from public.ia_repli_total where tache = $1 order by motif', [tache])
    expect(rows).toEqual([{ motif: 'escalade', total: 1 }, { motif: 'transitoire', total: 2 }])
  })
})
