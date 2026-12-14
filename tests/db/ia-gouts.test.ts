/**
 * Les goûts du foyer dans ce que l'assistant lit (migration 0620, amendement n° 14).
 *
 * Chaque cas pose ses goûts et ses recettes en superutilisateur, dans une transaction défaite à la fin, puis lit comme
 * la personne (`authenticated`). Le catalogue est commun à toute la base : les recettes d'ici naissent et meurent dans
 * la même transaction, sous un mot qu'aucune autre ne porte.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

let c: pg.Client
let sam: Actor
let lea: Actor
let autre: Actor
let orphelin: string

const PLAT = 'Quorbalix'

beforeAll(async () => {
  sam = await makeActor('ia-gouts-sam')
  lea = await makeActor('ia-gouts-lea')
  autre = await makeActor('ia-gouts-autre')
  orphelin = (await makeOrphan()).userId
  c = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await c.end()
})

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

/** Léa rejoint le foyer de Sam, puis chacun dit ses goûts. */
const gouts = (dits: { personne: () => Actor; vegetarian?: boolean; more_protein?: boolean }[]) => async () => {
  await c.query('update public.user_profile set household_id = $1 where id = $2', [sam.householdId, lea.userId])
  for (const dit of dits) {
    await c.query(
      `insert into public.person_food_preference (person_id, vegetarian, more_protein) values ($1, $2, $3)`,
      [dit.personne().userId, dit.vegetarian ?? false, dit.more_protein ?? false])
  }
}

const contexte = (personne: string, decor?: () => Promise<void>) =>
  lit<{ tastes: { vegetarian: boolean; more_protein: boolean } }>(
    personne, 'select public.ia_lit_contexte() as lecture', decor)

describe('les goûts dans le contexte du tour', () => {
  it('rien de dit : aucun goût', async () => {
    expect((await contexte(sam.userId)).tastes).toEqual({ vegetarian: false, more_protein: false })
  })

  it('l’union des membres du foyer, sans nommer personne', async () => {
    const decor = gouts([{ personne: () => lea, vegetarian: true }, { personne: () => sam, more_protein: true }])
    expect((await contexte(sam.userId, decor)).tastes).toEqual({ vegetarian: true, more_protein: true })
  })

  it('un autre foyer, ou une personne sans foyer, ne lit rien des goûts de celui-ci', async () => {
    const decor = gouts([{ personne: () => sam, vegetarian: true, more_protein: true }])
    expect((await contexte(autre.userId, decor)).tastes).toEqual({ vegetarian: false, more_protein: false })
    expect((await contexte(orphelin, decor)).tastes).toEqual({ vegetarian: false, more_protein: false })
  })

  it('la lecture interne ne prend aucun foyer ; la règle de la chair s’exécute sans privilège', async () => {
    const { rows } = await c.query(`
      select p.oid::regprocedure::text as fonction, p.prosecdef,
             has_function_privilege('anon', p.oid, 'execute') as anon,
             has_function_privilege('authenticated', p.oid, 'execute') as authenticated
        from pg_proc p
       where p.oid in ('private.ia_gouts_du_contexte()'::regprocedure,
                       'private.aliment_avec_chair(text, text)'::regprocedure,
                       'private.gouts_du_foyer(uuid)'::regprocedure)
       order by 1`)
    expect(rows).toEqual([
      { fonction: 'private.aliment_avec_chair(text,text)', prosecdef: false, anon: false, authenticated: true },
      { fonction: 'private.gouts_du_foyer(uuid)', prosecdef: false, anon: false, authenticated: false },
      { fonction: 'private.ia_gouts_du_contexte()', prosecdef: true, anon: false, authenticated: true },
    ])
  })
})

describe('la règle de la chair', () => {
  const avecChair = async (nom: string, sousGroupe: string | null) => {
    const { rows } = await c.query('select private.aliment_avec_chair($1, $2) as chair', [nom, sousGroupe])
    return rows[0].chair as boolean
  }

  it.each([
    ['Lardons', null],
    ['Bœuf haché 5% MG', null],
    ['Poulet, sauce au lait végétal', null],
    ['Filet de cabillaud', null],
    ['Fond de veau', null],
    ['Gélatine', null],
    ['Nuoc-mâm', null],
    ['Pâtes à la carbonara', null],
    ['Raie au court-bouillon', 'poissons cuits'],
    ['Terrine de la mer', 'produits à base de poissons et produits de la mer'],
  ])('« %s » est de la viande ou du poisson', async (nom, sousGroupe) => {
    expect(await avecChair(nom, sousGroupe)).toBe(true)
  })

  it.each([
    ['Lait de coco', null],
    ['Lait de poule', null],
    ['Pâtes fraîches', null],
    ['Pâte brisée', null],
    ['Steak haché végétal', null],
    ['Saucisse végétale', 'charcuteries et assimilés'],
    ['Lasagnes végétariennes', null],
    ['Tomate cœur de bœuf', null],
    ['Œuf de poule', null],
    ['Gratin sans viande', null],
    ['Bouillon de légumes', null],
    ['Groseille à maquereau', null],
    ['Quenelle au tofu', null],
    ['', null],
    [null, null],
  ])('« %s » n’en est pas', async (nom, sousGroupe) => {
    expect(await avecChair(nom as string, sousGroupe)).toBe(false)
  })
})

type Trouvees = { recipes: { title: string }[]; total: number }

/** Des recettes de Sam ; chaque ligne nomme un aliment du référentiel posé ici, ou un texte brut seul. */
const recettes = (posees: Record<string, { aliment?: [string, string | null]; texte?: string }[]>) => async () => {
  for (const [titre, lignes] of Object.entries(posees)) {
    const { rows } = await c.query(
      `insert into public.recipe (origin, owner_household_id, visibility, title)
       values ('manuelle', $1, 'privee', $2) returning id`, [sam.householdId, `${PLAT} ${titre}`])
    for (const [rang, ligne] of lignes.entries()) {
      let food: string | null = null
      if (ligne.aliment) {
        const [nom, sousGroupe] = ligne.aliment
        const aliment = await c.query(
          `insert into public.food (source, source_code, name, ciqual_subgroup) values ('off', $1, $2, $3) returning id`,
          [`ia-gouts-${randomUUID()}`, nom, sousGroupe])
        food = aliment.rows[0].id
      }
      await c.query(
        'insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id) values ($1, $2, $3, $4)',
        [rows[0].id, rang, ligne.texte ?? ligne.aliment?.[0], food])
    }
  }
}

const POSEES = {
  'aux lentilles': [{ aliment: ['Lentilles vertes', null] as [string, null] }, { texte: '1 brique de lait de coco' }],
  'au jambon': [{ aliment: ['Jambon blanc', 'charcuteries et assimilés'] as [string, string] }],
  'au saumon': [{ texte: '200 g de saumon fumé' }],
  'à la bolognaise': [{ aliment: ['Spaghetti', null] as [string, null] }],
}

const trouvees = (personne: string, decor: () => Promise<void>) =>
  lit<Trouvees>(personne, `select public.ia_lit_recettes('${PLAT}') as lecture`, decor)

const titres = (lu: Trouvees) => lu.recipes.map(r => r.title).sort()

describe('la recherche de recettes', () => {
  it('écarte, pour un foyer végétarien, la recette dont un aliment, un texte brut ou le titre est de la chair', async () => {
    const decor = async () => {
      await gouts([{ personne: () => lea, vegetarian: true }])()
      await recettes(POSEES)()
    }
    const lu = await trouvees(sam.userId, decor)
    expect(titres(lu)).toEqual([`${PLAT} aux lentilles`])
    expect(lu.total).toBe(1)
  })

  it('garde tout pour un foyer qui n’est pas végétarien, même s’il veut plus de protéines', async () => {
    const decor = async () => {
      await gouts([{ personne: () => sam, more_protein: true }])()
      await recettes(POSEES)()
    }
    expect(titres(await trouvees(sam.userId, decor))).toHaveLength(4)
  })
})
