/**
 * Ce que le routeur de l'assistant lit et rétablit (migration 0313) : l'état et la marge des maillons, les paliers
 * coupés, les lignes datées, le rétablissement après un succès, le solde remis à zéro par un `402`.
 *
 * Chaque test qui pose un réglage de l'instance le fait dans une transaction annulée : la pile locale sert à
 * d'autres bancs. Les instants joués sont en 2030, comme pour les compteurs de maillon.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const maillons: string[] = []
const pools: string[] = []

const OUVERTES_A_L_API = [
  'private.ia_route_etat(text[], text[])',
  'private.ia_maillon_retablit(text)',
  'private.ia_solde_nul()',
]
const T = '2030-03-04T10:00:00Z'

type Etat = {
  maillon: string; etat: string; jusqu_a: Date | null; depuis: Date | null; motif: string | null
  marge: string | null; fin_du_jour: Date; maintenant: Date; coupes: string[]; lignes_posees: string[]
}

function lettres(n = 10): string {
  return Array.from(randomUUID().replace(/-/g, '').slice(0, n), c => String.fromCharCode(97 + parseInt(c, 16))).join('')
}

async function maillon(palier: string, limites: [string, string, number][] = []): Promise<string> {
  const id = `${palier}/essai-${lettres()}`
  maillons.push(id)
  for (const [unite, fenetre, plafond] of limites) {
    await admin.query('insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond) values ($1, $2, $3, $4)',
      [id, unite, fenetre, plafond])
  }
  return id
}

function pool(): string {
  const palier = `essai_${lettres()}`
  pools.push(palier)
  return palier
}

/**
 * Une transaction de l'API à l'instant joué, après les réglages posés par l'administrateur, puis annulée : ni les
 * réglages ni ce que la fonction écrit ne restent.
 */
async function annulee<T>(instant: string, reglages: Record<string, unknown>, requete: string,
  parametres: unknown[] = []): Promise<T[]> {
  await admin.query('begin')
  try {
    for (const [cle, valeur] of Object.entries(reglages)) {
      await admin.query(`insert into public.instance_setting (key, value) values ($1, $2)
                         on conflict (key) do update set value = excluded.value`, [cle, JSON.stringify(valeur)])
    }
    await admin.query(`select set_config('popote.maintenant', $1, true)`, [instant])
    await admin.query('set local role popote_api')
    const { rows } = await admin.query(requete, parametres)
    return rows as T[]
  } finally {
    await admin.query('rollback')
  }
}

const etats = (cles: string[], lignes: string[] = [], reglages: Record<string, unknown> = {}, instant = T) =>
  annulee<Etat>(instant, reglages, 'select * from private.ia_route_etat($1, $2)', [cles, lignes])

async function consomme(cle: string, unite: string, fenetre: string, debut: string, plafond: number, quantite: number,
  reserve = 0) {
  await admin.query(`insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, plafond, consomme, reserve)
                     values ($1, $2, $3, $4, $5, $6, $7)`, [cle, unite, fenetre, debut, plafond, quantite, reserve])
}

async function pose(cle: string, etat: string, jusquA: string | null, depuis = T) {
  await admin.query(`insert into public.ia_maillon_etat (maillon, etat, jusqu_a, motif, depuis) values ($1, $2, $3, $4, $5)`,
    [cle, etat, jusquA, etat === 'ok' ? null : 'transitoire', depuis])
}

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  for (const table of ['ia_maillon_conso', 'ia_maillon_limite']) {
    await admin.query(`delete from public.${table} where maillon = any($1) or maillon = any($2)`, [maillons, pools])
  }
  await admin.query('delete from public.ia_maillon_etat where maillon = any($1)', [maillons])
  await admin.end()
})

describe('les droits', () => {
  it.each(['authenticated', 'service_role', 'anon', 'popote_internal'])('%s n’exécute aucune fonction du routeur', async role => {
    for (const fonction of OUVERTES_A_L_API) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', [role, fonction, 'execute'])
      expect(rows[0].peut, `${role} peut exécuter ${fonction}`).toBe(false)
    }
  })

  it('popote_api exécute les trois, sans lire lui-même l’état des maillons ni les réglages', async () => {
    for (const fonction of OUVERTES_A_L_API) {
      const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as peut', ['popote_api', fonction, 'execute'])
      expect(rows[0].peut, fonction).toBe(true)
    }
    for (const table of ['public.ia_maillon_etat', 'public.ia_maillon_conso', 'public.instance_setting']) {
      const { rows } = await admin.query('select has_table_privilege($1, $2, $3) as peut', ['popote_api', table, 'select'])
      expect(rows[0].peut, table).toBe(false)
    }
  })
})

describe('l’état de route', () => {
  it('un maillon jamais marqué est ok, sans marge quand rien ne le borne ; l’ordre demandé est gardé', async () => {
    const libre = await maillon('groq')
    const borne = await maillon('groq', [['requests', 'minute', 4]])

    const lignes = await etats([borne, libre])

    expect(lignes.map(l => [l.maillon, l.etat, l.jusqu_a, l.motif, l.marge === null ? null : Number(l.marge)])).toEqual([
      [borne, 'ok', null, null, 1],
      [libre, 'ok', null, null, null],
    ])
    expect(lignes[0].maintenant).toEqual(new Date(T))
  })

  it('la marge est la plus étroite des limites du maillon et de son palier, réserves comprises', async () => {
    const palier = pool()
    await admin.query(`insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond) values ($1, 'neurons', 'day', 1000)`,
      [palier])
    const cle = await maillon(palier, [['requests', 'minute', 10], ['tokens', 'minute', 8000]])
    await consomme(cle, 'requests', 'minute', '2030-03-04T10:00:00Z', 10, 2, 1)
    await consomme(palier, 'neurons', 'day', '2030-03-04T00:00:00Z', 1000, 600, 200)

    const [ligne] = await etats([cle])

    expect(Number(ligne.marge)).toBeCloseTo(0.2)
  })

  it('la marge ne lit que la fenêtre en cours, et ne descend pas sous zéro', async () => {
    const cle = await maillon('groq', [['requests', 'minute', 2], ['requests', 'day', 10]])
    await consomme(cle, 'requests', 'minute', '2030-03-04T09:59:00Z', 2, 2)
    await consomme(cle, 'requests', 'day', '2030-03-04T00:00:00Z', 10, 12)

    const [ligne] = await etats([cle])

    expect(Number(ligne.marge)).toBe(0)
    const [avant] = await etats([cle], [], {}, '2030-03-03T23:00:00Z')
    expect(Number(avant.marge)).toBe(1)
  })

  it('rend l’état, son instant de retour, son motif et le début de la série', async () => {
    const cle = await maillon('groq')
    await pose(cle, 'repos', '2030-03-04T10:02:00Z', '2030-03-04T09:59:00Z')

    const [ligne] = await etats([cle])

    expect([ligne.etat, ligne.jusqu_a, ligne.depuis, ligne.motif]).toEqual(
      ['repos', new Date('2030-03-04T10:02:00Z'), new Date('2030-03-04T09:59:00Z'), 'transitoire'])
  })

  it.each([
    ['gemini_gratuit', '2030-12-02T10:00:00Z', '2030-12-03T08:00:00Z'],
    ['gemini_payant', '2030-07-02T10:00:00Z', '2030-07-03T07:00:00Z'],
    ['groq', '2030-12-02T10:00:00Z', '2030-12-03T00:00:00Z'],
  ])('la fin du jour de %s suit l’heure du fournisseur', async (palier, instant, fin) => {
    const cle = await maillon(palier)

    const [ligne] = await etats([cle], [], {}, instant)

    expect(ligne.fin_du_jour).toEqual(new Date(fin))
  })

  it('les paliers et maillons coupés sont relus à chaque appel ; la liste vide ne coupe rien', async () => {
    const cle = await maillon('groq')

    expect((await etats([cle], [], { ia_paliers_coupes: { tiers: [] } }))[0].coupes).toEqual([])
    const [ligne] = await etats([cle], [], { ia_paliers_coupes: { tiers: ['gemini_gratuit', cle] } })
    expect(ligne.coupes).toEqual(['gemini_gratuit', cle])
  })

  it.each([
    [{ cut: ['groq'] }],
    [{ tiers: 'groq' }],
    [{ tiers: [1] }],
    [{ tiers: ['Groq'] }],
    [{ tiers: ['groq '] }],
  ])('une coupure illisible (%j) lève : aucun appel ne part tant qu’elle l’est', async valeur => {
    const cle = await maillon('groq')

    await expect(etats([cle], [], { ia_paliers_coupes: valeur })).rejects.toMatchObject({ code: '22000' })
  })

  it('une ligne datée n’est posée qu’à partir de sa date (Paris), et seulement bien écrite', async () => {
    const cle = await maillon('groq')
    const reglages = {
      ia_gemini_gratuit_accepte_le: { date: '2030-03-04' },
      ia_groq_zdr_confirme_le: { date: '2030-03-05' },
      ia_cloudflare_dpa_lu_le: { date: '2030-02-30' },
      ia_aipd_banque_le: '2030-03-01',
    }
    const lignes = ['ia_aipd_banque_le', 'ia_cloudflare_dpa_lu_le', 'ia_gemini_gratuit_accepte_le', 'ia_groq_zdr_confirme_le']

    expect((await etats([cle], lignes, reglages))[0].lignes_posees).toEqual(['ia_gemini_gratuit_accepte_le'])
    // Le 5 mars commence à 23:00 UTC le 4 à Paris.
    expect((await etats([cle], lignes, reglages, '2030-03-04T23:00:00Z'))[0].lignes_posees)
      .toEqual(['ia_gemini_gratuit_accepte_le', 'ia_groq_zdr_confirme_le'])
    expect((await etats([cle], [], reglages))[0].lignes_posees).toEqual([])
  })

  it.each([
    [[], []],
    [['groq'], []],
    [['groq/Essai'], []],
    [[null], []],
    [Array.from({ length: 101 }, (_, i) => `groq/m${i}`), []],
    [['groq/m'], ['assistant_actif']],
    [['groq/m'], [null]],
  ])('des maillons %j ou des lignes %j invalides lèvent', async (cles, lignes) => {
    await expect(etats(cles as string[], lignes as string[])).rejects.toMatchObject({ code: '22023' })
  })
})

describe('rétablir après un succès', () => {
  const retablit = (cle: string, instant = T) =>
    annulee<{ fait: boolean }>(instant, {}, 'select private.ia_maillon_retablit($1) as fait', [cle])

  async function etatApres(cle: string, instant = T) {
    await admin.query('begin')
    try {
      await admin.query(`select set_config('popote.maintenant', $1, true)`, [instant])
      await admin.query('set local role popote_api')
      const { rows: [{ fait }] } = await admin.query('select private.ia_maillon_retablit($1) as fait', [cle])
      await admin.query('reset role')
      const { rows: [etat] } = await admin.query('select etat, jusqu_a, motif from public.ia_maillon_etat where maillon = $1', [cle])
      return { fait, ...etat }
    } finally {
      await admin.query('rollback')
    }
  }

  it.each(['repos', 'epuise'])('un %s échu redevient ok', async etat => {
    const cle = await maillon('groq')
    await pose(cle, etat, '2030-03-04T09:59:00Z', '2030-03-04T09:50:00Z')

    expect(await etatApres(cle)).toEqual({ fait: true, etat: 'ok', jusqu_a: null, motif: null })
  })

  it('un repos en cours reste : un autre processus vient de voir le maillon échouer', async () => {
    const cle = await maillon('groq')
    await pose(cle, 'repos', '2030-03-04T10:01:00Z')

    expect(await etatApres(cle)).toMatchObject({ fait: false, etat: 'repos' })
  })

  it('un retrait ne se lève jamais ici, ni un maillon jamais marqué ne s’écrit', async () => {
    const retire = await maillon('groq')
    await pose(retire, 'retire', null)
    const neuf = await maillon('groq')

    expect(await etatApres(retire)).toMatchObject({ fait: false, etat: 'retire' })
    expect(await retablit(neuf)).toEqual([{ fait: false }])
    const { rows } = await admin.query('select from public.ia_maillon_etat where maillon = $1', [neuf])
    expect(rows).toEqual([])
  })

  it('un maillon invalide lève', async () => {
    await expect(retablit('groq')).rejects.toMatchObject({ code: '22023' })
  })
})

describe('le solde remis à zéro par un 402', () => {
  it('remet à zéro le solde déclaré, sans toucher aux autres réglages', async () => {
    await admin.query('begin')
    try {
      await admin.query(`update public.instance_setting set value = '{"amount": 5000000}' where key = 'ia_solde_prepaye_microusd'`)
      const { rows: [avant] } = await admin.query(`select value from public.instance_setting where key = 'assistant_actif'`)
      await admin.query('set local role popote_api')
      await admin.query('select private.ia_solde_nul()')
      await admin.query('reset role')

      const { rows: [solde] } = await admin.query(`select value from public.instance_setting where key = 'ia_solde_prepaye_microusd'`)
      const { rows: [apres] } = await admin.query(`select value from public.instance_setting where key = 'assistant_actif'`)
      expect(solde.value).toEqual({ amount: 0 })
      expect(apres).toEqual(avant)
    } finally {
      await admin.query('rollback')
    }
  })
})
