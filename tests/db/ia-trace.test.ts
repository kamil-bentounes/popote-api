/**
 * Le chemin d'un tour de l'assistant (migration 0560).
 *
 * Un pas par nœud fini, sous le seul identifiant du tour : aucune personne, aucun contenu, la liste des colonnes
 * est fermée. Les droits, la purge et la vue qui range chaque appel dans son pas se prouvent ici ; le chemin
 * qu'un vrai tour écrit, dans `tests/integration/ia/test_sse_base.py`.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const TRACE = 'private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, '
  + 'integer, integer, integer, integer, bigint, bigint, bigint, integer, text, uuid)'
const PAS = 'private.ia_trace_le_pas(uuid, integer, text, text, integer, integer, integer)'

let admin: pg.Client
const tours: string[] = []
const ouvertes: pg.Client[] = []

function tourNeuf(): string {
  const tour = randomUUID()
  tours.push(tour)
  return tour
}

type Pas = {
  rang: number
  graphe?: string
  noeud: string
  duree_ms?: number
  premier_mot_ms?: number | null
  chiffres_retires?: number
}

/** Une écriture telle que l'API la fait : le rôle `popote_api`, à l'heure posée de la base. */
async function enTantQueLApi(maintenant: string | undefined, sql: string, valeurs: unknown[]): Promise<void> {
  const c = await connexion(URL_PG_ADMIN)
  ouvertes.push(c)
  await c.query('begin')
  try {
    if (maintenant) await c.query(`select set_config('popote.maintenant', $1, true)`, [maintenant])
    await c.query('set local role popote_api')
    await c.query(sql, valeurs)
    await c.query('commit')
  } catch (erreur) {
    await c.query('rollback')
    throw erreur
  }
}

const pas = (tour: string, p: Pas, maintenant?: string) => enTantQueLApi(maintenant,
  `select private.ia_trace_le_pas(p_tour => $1, p_rang => $2, p_graphe => $3, p_noeud => $4, p_duree_ms => $5,
     p_premier_mot_ms => $6, p_chiffres_retires => $7)`,
  [tour, p.rang, p.graphe ?? 'fil', p.noeud, p.duree_ms ?? 12, p.premier_mot_ms ?? null, p.chiffres_retires ?? 0])

const appel = (tour: string | null, graphe: string, noeud: string, maillon: string, maintenant: string) =>
  enTantQueLApi(maintenant,
    `select private.ia_trace_appel(
       p_personne => null, p_graphe => $1, p_noeud => $2, p_tache => 'repondre_directe', p_maillon_demande => $3,
       p_maillon_servi => $3, p_fournisseur => 'groq', p_mode => 'normal', p_cache => false, p_tentatives => 1,
       p_motif => null, p_jetons_entree => 10, p_jetons_cache => 0, p_jetons_sortie => 10,
       p_jetons_reflexion => 0, p_reserve_microusd => 100, p_cout_microusd => 40, p_cout_vise_microusd => 50,
       p_duree_ms => 300, p_issue => 'ok', p_tour => $4)`,
    [graphe, noeud, maillon, tour])

async function chemin(tour: string) {
  const { rows } = await admin.query(
    `select rang, graphe, noeud, duree_ms, premier_mot_ms, chiffres_retires, appels
       from public.ia_chemin_du_tour where tour_id = $1 order by rang`, [tour])
  return rows
}

const maillons = (ligne: { appels: { maillon_servi: string }[] }) => ligne.appels.map(a => a.maillon_servi)

beforeAll(async () => {
  admin = await connexion()
})

afterEach(async () => {
  await Promise.all(ouvertes.splice(0).map(c => c.end().catch(() => {})))
})

afterAll(async () => {
  await admin.query('delete from public.ia_trace where tour_id = any($1)', [tours])
  await admin.query('delete from public.ia_appel where tour_id = any($1)', [tours])
  await admin.end()
})

describe('les droits', () => {
  it.each(['authenticated', 'anon', 'service_role', 'popote_internal'])('%s n’écrit ni pas ni appel', async role => {
    for (const fonction of [PAS, TRACE]) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut',
        [role, fonction, 'execute'])
      expect(rows[0].peut, `${role} ${fonction}`).toBe(false)
    }
  })

  it('popote_api écrit un pas et un appel qui nomme son tour', async () => {
    for (const fonction of [PAS, TRACE]) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut',
        ['popote_api', fonction, 'execute'])
      expect(rows[0].peut, fonction).toBe(true)
    }
  })

  it.each(['authenticated', 'anon', 'service_role', 'popote_api', 'popote_internal'])(
    '%s ne lit ni n’écrit la table ni sa vue', async role => {
      for (const relation of ['public.ia_trace', 'public.ia_chemin_du_tour']) {
        for (const droit of ['select', 'insert', 'update', 'delete']) {
          const { rows } = await admin.query('select has_table_privilege($1, $2, $3) as peut', [role, relation, droit])
          expect(rows[0].peut, `${role} ${droit} ${relation}`).toBe(false)
        }
      }
    })

  it('la vue lit avec les droits de qui la lit, pas de son propriétaire', async () => {
    const { rows } = await admin.query(
      `select 'security_invoker=true' = any(reloptions) as invoker from pg_class
        where oid = 'public.ia_chemin_du_tour'::regclass`)
    expect(rows[0].invoker).toBe(true)
  })
})

describe('aucun contenu', () => {
  it('la liste des colonnes est fermée : une colonne de plus fait échouer ce test', async () => {
    const { rows } = await admin.query(
      `select column_name, data_type from information_schema.columns
        where table_schema = 'public' and table_name = 'ia_trace' order by ordinal_position`)
    expect(rows.map(r => `${r.column_name} ${r.data_type}`)).toEqual([
      'tour_id uuid',
      'rang smallint',
      'cree_le timestamp with time zone',
      'graphe text',
      'noeud text',
      'duree_ms integer',
      'premier_mot_ms integer',
      'chiffres_retires smallint',
    ])
  })

  it.each([
    ['graphe', 'Sam est allergique'],
    ['noeud', 'repondre: Léa'],
    ['noeud', 'Repondre'],
    ['noeud', `a${'b'.repeat(63)}`],
  ])('un texte libre dans « %s » est refusé', async (champ, valeur) => {
    await expect(pas(tourNeuf(), { rang: 1, noeud: 'contexte', [champ]: valeur }))
      .rejects.toMatchObject({ code: '23514' })
  })

  it.each([
    ['rang', 0], ['rang', 201], ['duree_ms', -1], ['premier_mot_ms', -1], ['chiffres_retires', -1],
  ])('« %s » à %i est refusé', async (champ, valeur) => {
    await expect(pas(tourNeuf(), { rang: 1, noeud: 'contexte', [champ]: valeur }))
      .rejects.toMatchObject({ code: '23514' })
  })

  it('un rang ne s’écrit qu’une fois par tour', async () => {
    const tour = tourNeuf()
    await pas(tour, { rang: 1, noeud: 'ouvrir_tour' })
    await expect(pas(tour, { rang: 1, noeud: 'contexte' })).rejects.toMatchObject({ code: '23505' })
  })
})

describe('le pas et l’appel', () => {
  it('un pas s’écrit à l’heure de la base, et l’appel garde son tour', async () => {
    const tour = tourNeuf()
    await appel(tour, 'fil', 'aiguillage', 'groq/qwen/qwen3.8-27b', '2027-03-10T09:15:00.100Z')
    await pas(tour, { rang: 3, noeud: 'aiguillage', duree_ms: 340, chiffres_retires: 2 }, '2027-03-10T09:15:00.200Z')

    const { rows: [ligne] } = await admin.query('select * from public.ia_trace where tour_id = $1', [tour])
    expect(ligne).toEqual({ tour_id: tour, rang: 3, cree_le: new Date('2027-03-10T09:15:00.200Z'), graphe: 'fil',
      noeud: 'aiguillage', duree_ms: 340, premier_mot_ms: null, chiffres_retires: 2 })
    const { rows: appels } = await admin.query('select tour_id from public.ia_appel where tour_id = $1', [tour])
    expect(appels).toHaveLength(1)
  })
})

describe('la vue', () => {
  it('range chaque appel dans le pas de son nœud qui l’a suivi, même quand le nœud joue deux fois', async () => {
    const tour = tourNeuf()
    const ailleurs = tourNeuf()
    const heure = (s: number) => `2027-03-10T09:15:${String(s).padStart(2, '0')}Z`
    await pas(tour, { rang: 1, noeud: 'contexte' }, heure(1))
    await appel(tour, 'fil', 'aiguillage', 'groq/aiguille', heure(2))
    await pas(tour, { rang: 2, noeud: 'aiguillage' }, heure(3))
    await appel(tour, 'repondre', 'appeler_modele', 'groq/premier', heure(4))
    await appel(ailleurs, 'repondre', 'appeler_modele', 'groq/autre_tour', heure(4))
    await appel(null, 'repondre', 'appeler_modele', 'groq/sans_tour', heure(4))
    await appel(tour, 'fil', 'appeler_modele', 'groq/autre_graphe', heure(4))
    await pas(tour, { rang: 3, graphe: 'repondre', noeud: 'appeler_modele', chiffres_retires: 1 }, heure(5))
    await pas(tour, { rang: 4, graphe: 'repondre', noeud: 'executer_outils' }, heure(6))
    await appel(tour, 'repondre', 'appeler_modele', 'groq/second', heure(7))
    await appel(tour, 'repondre', 'appeler_modele', 'groq/repli', heure(8))
    await pas(tour, { rang: 5, graphe: 'repondre', noeud: 'appeler_modele' }, heure(9))
    await pas(tour, { rang: 6, noeud: 'repondre', premier_mot_ms: 900 }, heure(10))

    const lignes = await chemin(tour)

    expect(lignes.map(l => [l.rang, l.graphe, l.noeud, maillons(l)])).toEqual([
      [1, 'fil', 'contexte', []],
      [2, 'fil', 'aiguillage', ['groq/aiguille']],
      [3, 'repondre', 'appeler_modele', ['groq/premier']],
      [4, 'repondre', 'executer_outils', []],
      [5, 'repondre', 'appeler_modele', ['groq/second', 'groq/repli']],
      [6, 'fil', 'repondre', []],
    ])
    expect(lignes[2]).toMatchObject({ chiffres_retires: 1, premier_mot_ms: null })
    expect(lignes[5].premier_mot_ms).toBe(900)
    expect(lignes[1].appels[0]).toEqual({ tache: 'repondre_directe', maillon_servi: 'groq/aiguille', mode: 'normal',
      cache: false, tentatives: 1, motif: null, duree_ms: 300, issue: 'ok' })
  })

  it('range les appels d’une branche d’un seul nœud, tracés sous son graphe, au nœud racine de ce nom', async () => {
    const tour = tourNeuf()
    await appel(tour, 'aider', 'aider', 'groq/aide', '2027-03-10T09:15:01Z')
    await pas(tour, { rang: 1, noeud: 'aider' }, '2027-03-10T09:15:02Z')
    await appel(tour, 'repondre', 'appeler_modele', 'groq/reponse', '2027-03-10T09:15:03Z')
    await pas(tour, { rang: 2, graphe: 'repondre', noeud: 'appeler_modele' }, '2027-03-10T09:15:04Z')
    await pas(tour, { rang: 3, noeud: 'repondre' }, '2027-03-10T09:15:05Z')

    expect((await chemin(tour)).map(l => [l.graphe, l.noeud, maillons(l)])).toEqual([
      ['fil', 'aider', ['groq/aide']],
      ['repondre', 'appeler_modele', ['groq/reponse']],
      ['fil', 'repondre', []],
    ])
  })
})

describe('la purge', () => {
  it('efface les pas de plus de 90 jours, et rien de plus récent', async () => {
    const vieux = tourNeuf()
    const recent = tourNeuf()
    await pas(vieux, { rang: 1, noeud: 'ouvrir_tour' }, '2027-04-01T11:59:00Z')
    await pas(recent, { rang: 1, noeud: 'ouvrir_tour' }, '2027-04-01T12:01:00Z')

    await admin.query(`select set_config('popote.maintenant', '2027-06-30T12:00:00Z', false)`)
    try {
      await admin.query('select private.ia_appel_purge()')
    } finally {
      await admin.query(`select set_config('popote.maintenant', '', false)`)
    }

    const { rows } = await admin.query('select tour_id from public.ia_trace where tour_id = any($1)',
      [[vieux, recent]])
    expect(rows.map(r => r.tour_id)).toEqual([recent])
  })
})
