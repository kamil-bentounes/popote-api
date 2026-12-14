/**
 * Les allergies du foyer dans ce que l'assistant lit (migration 0329, I17f).
 *
 * `private.allergies_du_foyer` (0265) attend la décision du propriétaire et ne rend rien : chaque cas la remplace par
 * une version d'essai dans une transaction défaite à la fin, en superutilisateur, puis lit comme la personne
 * (`authenticated`). Le catalogue et le référentiel sont communs à toute la base : les recettes et les aliments d'ici
 * naissent et meurent dans la même transaction.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

let c: pg.Client
let sam: Actor
let autre: Actor
let orphelin: string

// Un mot qu'aucune autre recette de la base ne porte : la recherche ne trouve que celles d'ici.
const PLAT = 'Zorbaflan'

beforeAll(async () => {
  sam = await makeActor('ia-contraintes-sam')
  autre = await makeActor('ia-contraintes-autre')
  orphelin = (await makeOrphan()).userId
  c = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await c.end()
})

/** Le foyer de Sam a dit ces allergènes (et seulement le sien). */
const allergies = (...codes: string[]) => async () => {
  await c.query(`
    create or replace function private.allergies_du_foyer(p_household uuid) returns table (allergen text)
    language sql stable set search_path = '' as $$
      select a from pg_catalog.unnest('{${codes.join(',')}}'::text[]) a where p_household = '${sam.householdId}'::uuid
    $$`)
}

/** Lit comme la personne ; `decor` pose ce qu'il faut en superutilisateur, dans la même transaction. */
async function lit<T>(personne: string, requete: string, decor?: () => Promise<void>): Promise<T> {
  await c.query('begin')
  try {
    if (decor) await decor()
    await c.query(`select set_config('request.jwt.claims', $1, true)`,
      [JSON.stringify({ sub: personne, role: 'authenticated' })])
    await c.query('set local role authenticated')
    const { rows } = await c.query(requete)
    return rows[0].lecture as T
  } finally {
    await c.query('rollback')
  }
}

const contexte = (personne: string, decor?: () => Promise<void>) =>
  lit<{ allergies: string[] }>(personne, 'select public.ia_lit_contexte() as lecture', decor)

describe('le contexte du tour', () => {
  it('sans allergie enregistrée avec l’accord du foyer, rien n’est lu', async () => {
    expect((await contexte(sam.userId)).allergies).toEqual([])
  })

  it('rend les allergènes du foyer, triés et sans doublon, sans nommer personne', async () => {
    const lu = await contexte(sam.userId, allergies('peanut', 'milk', 'peanut'))
    expect(lu.allergies).toEqual(['milk', 'peanut'])
  })

  it('un autre foyer, ou une personne sans foyer, ne lit rien des allergies de Sam', async () => {
    expect((await contexte(autre.userId, allergies('peanut'))).allergies).toEqual([])
    expect((await contexte(orphelin, allergies('peanut'))).allergies).toEqual([])
  })

  it('la fonction interne ne prend aucun foyer : seul le sien se lit', async () => {
    const { rows } = await c.query(`
      select p.pronargs, p.prosecdef, has_function_privilege('anon', p.oid, 'execute') as anon,
             has_function_privilege('authenticated', p.oid, 'execute') as authenticated
        from pg_proc p where p.oid = 'private.ia_allergies_du_contexte()'::regprocedure`)
    expect(rows).toEqual([{ pronargs: 0, prosecdef: true, anon: false, authenticated: true }])
  })
})

type Trouvees = { recipes: { title: string }[]; total: number }

/** Une ligne reconnue sans certitude (moins de 0,80), que la personne a pu confirmer depuis. */
type Douteuse = { aliment: string; state?: string }

/**
 * Des aliments de référence et des recettes de Sam ; chaque recette nomme ses aliments (`null` : non reconnu), sûrs
 * ou reconnus à 0,5.
 */
const recettes = (posees: Record<string, (string | Douteuse | null)[]>) => async () => {
  const aliments: Record<string, string> = {}
  for (const [nom, contient, nonVerifiable] of [
    ['neutre', [], []],
    ['arachide', ['peanut'], []],
    ['sauce', [], ['peanut']],
  ] as const) {
    aliments[nom] = await aliment(nom, { contains: [...contient], unverifiable: [...nonVerifiable] })
  }
  aliments.inconnu = await aliment('inconnu', null)
  for (const [titre, ingredients] of Object.entries(posees)) {
    const { rows } = await c.query(
      `insert into public.recipe (origin, owner_household_id, visibility, title)
       values ('manuelle', $1, 'privee', $2) returning id`, [sam.householdId, `${PLAT} ${titre}`])
    for (const [rang, ligne] of ingredients.entries()) {
      const douteuse = typeof ligne === 'object' && ligne !== null
      const nom = douteuse ? ligne.aliment : ligne
      await c.query(
        `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, confidence, state)
         values ($1, $2, $3, $4, $5, $6)`,
        [rows[0].id, rang, nom ?? 'un reste', nom === null ? null : aliments[nom], douteuse ? 0.5 : null,
         douteuse ? ligne.state ?? null : null])
    }
  }
}

async function aliment(nom: string, allergenes: { contains: string[]; unverifiable: string[] } | null) {
  const { rows } = await c.query(
    `insert into public.food (source, source_code, name) values ('off', $1, $2) returning id`,
    [`ia-contraintes-${randomUUID()}`, `${PLAT} ${nom}`])
  if (allergenes) {
    await c.query('insert into public.food_allergen (food_id, contains, unverifiable) values ($1, $2, $3)',
      [rows[0].id, allergenes.contains, allergenes.unverifiable])
  }
  return rows[0].id as string
}

const POSEES = {
  neutre: ['neutre'],
  arachide: ['neutre', 'arachide'],
  sauce: ['sauce'],
  inconnu: ['inconnu'],
  libre: [null],
  vide: [],
  douteuse: [{ aliment: 'neutre' }],
  confirmee: [{ aliment: 'neutre', state: 'recognized' }],
}

const cherche = (personne: string, decor: () => Promise<void>) =>
  lit<Trouvees>(personne, `select public.ia_lit_recettes('${PLAT.toLowerCase()}') as lecture`, decor)
const titres = (lu: Trouvees) => lu.recipes.map(r => r.title.replace(`${PLAT} `, '')).sort()

describe('les recettes que l’assistant trouve', () => {
  it('sans allergie, toutes', async () => {
    const lu = await cherche(sam.userId, recettes(POSEES))
    expect(titres(lu)).toEqual(['arachide', 'confirmee', 'douteuse', 'inconnu', 'libre', 'neutre', 'sauce', 'vide'])
    expect(lu.total).toBe(8)
  })

  it('écarte celle qui contient l’allergène, et celle qu’on ne peut pas vérifier', async () => {
    const decor = async () => { await allergies('peanut')(); await recettes(POSEES)() }
    const lu = await cherche(sam.userId, decor)
    expect(titres(lu)).toEqual(['confirmee', 'neutre', 'vide'])
    expect(lu.total).toBe(3)
  })

  it('un autre allergène n’écarte que ce qui ne se vérifie pas', async () => {
    const decor = async () => { await allergies('milk')(); await recettes(POSEES)() }
    expect(titres(await cherche(sam.userId, decor))).toEqual(['arachide', 'confirmee', 'neutre', 'sauce', 'vide'])
  })
})
