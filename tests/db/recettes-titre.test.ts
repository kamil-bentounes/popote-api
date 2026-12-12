/**
 * Ce que la migration 0332 doit tenir : le titre d'une recette, clé de tri de la liste et donc partie de son curseur,
 * tient en 200 caractères (`docs/normes-api.md` § 3.4). Un titre nul reste permis.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion } from './helpers/pg'

let owner: pg.Client
const recipes: string[] = []

async function insert(title: string | null) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, visibility) values ($1, 'manuelle', 'privee') returning id`, [title])
  recipes.push(rows[0].id)
}

beforeAll(async () => { owner = await connexion() })
afterAll(async () => {
  await owner.query('delete from public.recipe where id = any($1)', [recipes])
  await owner.end()
})

describe('0332 · le titre d’une recette', () => {
  it('tient en 200 caractères, nul compris', async () => {
    await insert('é'.repeat(200))
    await insert(null)
  })

  it('refuse un 201e caractère', async () => {
    await expect(insert('é'.repeat(201))).rejects.toMatchObject({ code: '23514', constraint: 'recipe_title_length' })
  })
})
