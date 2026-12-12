/**
 * Le cache de résultats de l'assistant (migration 0314) : par foyer, une lecture non validée vit 10 minutes, une
 * lecture validée 30 jours ; la validation désigne la lecture vue par son empreinte ; l'effacement d'une personne
 * efface ses lignes, la suppression du foyer les siennes.
 *
 * Chaque scénario joue dans une transaction annulée, à des instants de 2030 : la pile locale sert à d'autres bancs.
 */
import { createHash, randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

const OUVERTES_A_L_API = [
  'private.ia_cache_lit(uuid, uuid, text)',
  'private.ia_cache_garde(uuid, uuid, text, text, text, text, jsonb, text, text)',
  'private.ia_cache_valide(uuid, uuid, text, text)',
]
const FERMEES = ['private.ia_cache_membre(uuid, uuid)', 'private.efface_ia_cache(uuid)', 'private.ia_cache_purge()']
const ROLES = ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']
const T = '2030-03-04T10:00:00Z'
const MAILLON = 'gemini_payant/gemini-3.5-flash-lite'
const LECTURE = { nom: 'pâtes', portions: 4 }

type Ligne = { resultat: unknown; empreinte: string; maillon: string; mode: string }

function cle(texte = randomUUID()): string {
  return createHash('sha256').update(texte).digest('hex')
}

/** La base ne recalcule pas l'empreinte : celle de l'API est opaque pour elle. */
const empreinte = (resultat: unknown): string => cle(JSON.stringify(resultat))
const gardee = (resultat: unknown = LECTURE): Ligne =>
  ({ resultat, empreinte: empreinte(resultat), maillon: MAILLON, mode: 'normal' })

function plus(minutes: number, depuis = T): string {
  return new Date(Date.parse(depuis) + minutes * 60_000).toISOString()
}

const JOURS = 24 * 60

async function foyer(): Promise<string> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `cache-${id.slice(0, 8)}`])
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
    [id, foyerId, `cache-${id.slice(0, 6)}`])
  return id
}

/** Ce que l'API ferait à un instant donné, dans la transaction du scénario. */
type Api = (instant: string, requete: string, parametres?: unknown[]) => Promise<pg.QueryResult>

/** Un scénario dans une transaction annulée ; `api` agit comme `popote_api`, `admin` hors de ce rôle. */
async function scenario(corps: (api: Api) => Promise<void>): Promise<void> {
  await admin.query('begin')
  try {
    await corps(async (instant, requete, parametres = []) => {
      await admin.query(`select set_config('popote.maintenant', $1, true)`, [instant])
      await admin.query('set local role popote_api')
      // Une erreur annule la transaction, et le retour arrière rend le rôle : rien à rendre ici.
      const resultat = await admin.query(requete, parametres)
      await admin.query('reset role')
      return resultat
    })
  } finally {
    await admin.query('rollback')
  }
}

const garde = (api: Api, instant: string, f: string, p: string, c: string, resultat: unknown = LECTURE,
  remplace: string | null = null) =>
  api(instant, `select private.ia_cache_garde($1, $2, $3, 'lire_recette_texte', $4, 'normal', $5, $6, $7)`,
    [f, p, c, MAILLON, JSON.stringify(resultat), empreinte(resultat), remplace])

const lit = async (api: Api, instant: string, f: string, p: string, c: string): Promise<Ligne[]> =>
  (await api(instant, 'select * from private.ia_cache_lit($1, $2, $3)', [f, p, c])).rows as Ligne[]

const valide = async (api: Api, instant: string, f: string, p: string, c: string, vue: unknown = LECTURE)
  : Promise<boolean> =>
  (await api(instant, 'select private.ia_cache_valide($1, $2, $3, $4) as ok', [f, p, c, empreinte(vue)])).rows[0].ok

const lignes = async (c: string): Promise<number> =>
  (await admin.query('select count(*)::int as n from public.ia_cache_resultat where cle = $1', [c])).rows[0].n

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les droits', () => {
  it('seule l’API exécute la lecture, la garde et la validation ; l’effacement et la purge ne sont à personne', async () => {
    for (const fonction of [...OUVERTES_A_L_API, ...FERMEES]) {
      for (const role of ROLES) {
        const { rows } = await admin.query('select has_function_privilege($1, $2, $3) as ok',
          [role, fonction, 'execute'])
        expect([fonction, role, rows[0].ok]).toEqual([fonction, role,
          role === 'popote_api' && OUVERTES_A_L_API.includes(fonction)])
      }
    }
  })

  it('aucun rôle ne lit ni n’écrit la table : tout passe par les fonctions', async () => {
    for (const role of ROLES) {
      for (const droit of ['select', 'insert', 'update', 'delete']) {
        const { rows } = await admin.query('select has_table_privilege($1, $2, $3) as ok',
          [role, 'public.ia_cache_resultat', droit])
        expect([role, droit, rows[0].ok]).toEqual([role, droit, false])
      }
    }
  })

  it('les colonnes sont fermées : ni image, ni page, ni texte d’entrée, seulement la clé et la lecture', async () => {
    const { rows } = await admin.query(`select column_name from information_schema.columns
      where table_schema = 'public' and table_name = 'ia_cache_resultat' order by ordinal_position`)
    expect(rows.map(r => r.column_name)).toEqual(
      ['household_id', 'cle', 'person_id', 'tache', 'maillon', 'mode', 'resultat', 'empreinte', 'cree_le', 'valide_le',
        'expire_le'])
  })
})

describe('la lecture', () => {
  it('rend ce qui a été gardé, au même foyer', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const lea = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      expect(await lit(api, plus(1), f, lea, c)).toEqual([gardee()])
    })
  })

  it('un autre foyer ne lit rien, même avec la même clé', async () => {
    const f = await foyer()
    const autre = await foyer()
    const sam = await personne(f)
    const voisin = await personne(autre)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      expect(await lit(api, plus(1), autre, voisin, c)).toEqual([])
    })
  })

  it('refuse une personne qui n’est pas du foyer', async () => {
    const f = await foyer()
    const autre = await foyer()
    const voisin = await personne(autre)
    await scenario(async api => {
      await expect(lit(api, T, f, voisin, cle())).rejects.toThrow(/la personne n'est pas du foyer/)
    })
    await scenario(async api => {
      await expect(garde(api, T, f, voisin, cle())).rejects.toThrow(/la personne n'est pas du foyer/)
    })
    await scenario(async api => {
      await expect(valide(api, T, f, voisin, cle())).rejects.toThrow(/la personne n'est pas du foyer/)
    })
  })

  it('refuse une clé qui n’est pas une empreinte SHA-256', async () => {
    const f = await foyer()
    const sam = await personne(f)
    await scenario(async api => {
      await expect(garde(api, T, f, sam, 'https://exemple.fr/recette')).rejects.toThrow(/ia_cache_resultat_cle_check/)
    })
  })
})

describe('les durées', () => {
  it('une lecture non validée vit 10 minutes', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      expect(await lit(api, plus(9), f, sam, c)).toHaveLength(1)
      expect(await lit(api, plus(10), f, sam, c)).toEqual([])
    })
  })

  it('une lecture validée vit 30 jours après sa validation', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      expect(await valide(api, plus(5), f, sam, c)).toBe(true)
      expect(await lit(api, plus(5 + 30 * JOURS - 1), f, sam, c)).toHaveLength(1)
      expect(await lit(api, plus(5 + 30 * JOURS), f, sam, c)).toEqual([])
    })
  })

  it('une lecture expirée ne se valide plus : elle n’est plus celle que la personne a vue', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      expect(await valide(api, plus(10), f, sam, c)).toBe(false)
      expect(await valide(api, T, f, sam, cle())).toBe(false)
    })
  })

  it('une lecture validée n’est pas remplacée par une nouvelle lecture non validée', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      await valide(api, plus(1), f, sam, c)
      await garde(api, plus(2), f, sam, c, { nom: 'autre chose', portions: 1 })
      expect((await lit(api, plus(20), f, sam, c))[0].resultat).toEqual(LECTURE)
    })
  })

  it('une lecture non validée est remplacée par la suivante, et repart pour 10 minutes', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    const suivante = { nom: 'pâtes au pistou', portions: 2 }
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      await garde(api, plus(8), f, sam, c, suivante)
      expect(await lit(api, plus(17), f, sam, c)).toEqual([gardee(suivante)])
    })
  })

  it('la validation désigne la lecture vue : une autre gardée entre-temps sous la même clé n’est pas validée', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const lea = await personne(f)
    const c = cle()
    const autre = { nom: 'pâtes au pistou', portions: 2 }
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      // Léa lit la même entrée en même temps : sa lecture, différente, remplace celle que Sam a vue.
      await garde(api, plus(1), f, lea, c, autre)
      expect(await valide(api, plus(2), f, sam, c, LECTURE)).toBe(false)
      expect(await lit(api, plus(11), f, sam, c)).toEqual([])
      await garde(api, plus(12), f, lea, c, autre)
      expect(await valide(api, plus(13), f, lea, c, autre)).toBe(true)
    })
  })

  it('une lecture validée qui ne suit plus son schéma est remplacée par sa relecture, et elle seule', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    const relue = { nom: 'pâtes', portions: 4, minutes: 20 }
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      await valide(api, plus(1), f, sam, c)
      await garde(api, plus(2), f, sam, c, relue, empreinte({ nom: 'autre chose' }))
      expect(await lit(api, plus(20), f, sam, c)).toEqual([gardee()])
      await garde(api, plus(21), f, sam, c, relue, empreinte(LECTURE))
      expect(await lit(api, plus(30), f, sam, c)).toEqual([gardee(relue)])
      expect(await lit(api, plus(31), f, sam, c)).toEqual([])
    })
  })

  it('la purge retire ce qui a expiré, rien d’autre', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const perimee = cle()
    const validee = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, perimee)
      await garde(api, T, f, sam, validee)
      await valide(api, T, f, sam, validee)
      await admin.query(`select set_config('popote.maintenant', $1, true)`, [plus(11)])
      await admin.query('select private.ia_cache_purge()')
      expect([await lignes(perimee), await lignes(validee)]).toEqual([0, 1])
    })
  })
})

describe('l’effacement', () => {
  it('efface les lignes de la personne, pas celles de l’autre membre', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const lea = await personne(f)
    const deSam = cle()
    const deLea = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, deSam)
      await garde(api, T, f, lea, deLea)
      await admin.query('select private.efface_ia_cache($1)', [sam])
      expect([await lignes(deSam), await lignes(deLea)]).toEqual([0, 1])
    })
  })

  it('la lecture validée passe à qui l’a validée : c’est son effacement qui l’emporte', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const lea = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      await valide(api, plus(1), f, lea, c)
      await admin.query('select private.efface_ia_cache($1)', [sam])
      expect(await lignes(c)).toBe(1)
      await admin.query('select private.efface_ia_cache($1)', [lea])
      expect(await lignes(c)).toBe(0)
    })
  })

  it('la suppression d’un compte efface ses lignes', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      await admin.query('delete from auth.users where id = $1', [sam])
      expect(await lignes(c)).toBe(0)
    })
  })

  it('la suppression du foyer (le départ du dernier membre) efface les siennes', async () => {
    const f = await foyer()
    const ailleurs = await foyer()
    const sam = await personne(f)
    const c = cle()
    await scenario(async api => {
      await garde(api, T, f, sam, c)
      // Sam vit ailleurs : seul le foyer peut emporter la ligne.
      await admin.query('update public.user_profile set household_id = $2 where id = $1', [sam, ailleurs])
      await admin.query('delete from public.household where id = $1', [f])
      expect(await lignes(c)).toBe(0)
    })
  })
})
