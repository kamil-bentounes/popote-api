/**
 * Ce que la migration 0660 doit tenir : les recettes reprises telles quelles de l'ancienne appli se lisent comme
 * celles qu'écrit la nouvelle. Une recette sans étape n'a ni temps actif ni plan, et les textes n'ont plus
 * d'apostrophe encodée ni de `<br>` laissés par les sites.
 *
 * `private.repare_les_recettes_heritees()` touche toute la base : chaque cas joue dans une transaction annulée,
 * qui ne voit que ses recettes et ne laisse rien derrière elle.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion } from './helpers/pg'

let owner: pg.Client

beforeAll(async () => {
  owner = await connexion()
})

afterAll(async () => {
  await owner.end()
})

/** Une recette du catalogue telle que l'ancienne appli l'a laissée ; ses lignes sont sûres, donc gardées (0006). */
async function legacyRecipe(steps: { text: string; duration_min: number | null }[], lines: string[] = []) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, yield_servings, plannable, active_time_min, source_url)
     values ('Banc 0660', 'importee', 2, true, 0, 'https://exemple.test/' || gen_random_uuid()) returning id`)
  const id = rows[0].id as string
  for (const [ordinal, step] of steps.entries())
    await owner.query(
      `insert into public.recipe_step (recipe_id, ordinal, text, duration_min, load_type, confidence)
       values ($1, $2, $3, $4, 'actif', 0.9)`,
      [id, ordinal + 1, step.text, step.duration_min])
  for (const [ordinal, text] of lines.entries())
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, confidence) values ($1, $2, $3, 0.9)`,
      [id, ordinal + 1, text])
  return id
}

async function inRolledBackTransaction(play: () => Promise<void>) {
  await owner.query('begin')
  try {
    await play()
  } finally {
    await owner.query('rollback')
  }
}

const repair = async () => (await owner.query('select private.repare_les_recettes_heritees() as count')).rows[0].count as number

describe('les recettes héritées de l’ancienne appli', () => {
  it('une recette sans étape n’a plus de temps actif, et ne se planifie plus', async () => {
    await inRolledBackTransaction(async () => {
      const id = await legacyRecipe([])
      await repair()
      const { rows } = await owner.query('select plannable, active_time_min from public.recipe where id = $1', [id])
      expect(rows[0]).toEqual({ plannable: false, active_time_min: null })
    })
  })

  it('une recette dont chaque étape a sa durée reste planifiable, avec son temps actif', async () => {
    await inRolledBackTransaction(async () => {
      const id = await legacyRecipe([{ text: 'Émince', duration_min: 5 }, { text: 'Saisis', duration_min: 3 }])
      await repair()
      const { rows } = await owner.query('select plannable, active_time_min from public.recipe where id = $1', [id])
      expect(rows[0].plannable).toBe(true)
      expect(Number(rows[0].active_time_min)).toBe(8)
    })
  })

  it('les apostrophes encodées et les <br> des sites disparaissent des étapes et des ingrédients', async () => {
    await inRolledBackTransaction(async () => {
      const id = await legacyRecipe(
        [{ text: 'Verse l&#39;huile.<br>', duration_min: 1 }, { text: 'Mixe<br/>puis sers l&#x27;ensemble. <br>', duration_min: 2 }],
        ['1 c. à soupe  Huile d&#039;olive', 'Sel & poivre'])
      await repair()
      const steps = await owner.query('select text from public.recipe_step where recipe_id = $1 order by ordinal', [id])
      expect(steps.rows.map((r) => r.text)).toEqual(['Verse l\'huile.', 'Mixe puis sers l\'ensemble.'])
      const lines = await owner.query(
        `select raw_text, comparable_text = public.nom_comparable(raw_text) as searchable
           from public.recipe_ingredient where recipe_id = $1 order by ordinal`, [id])
      expect(lines.rows).toEqual([
        { raw_text: '1 c. à soupe  Huile d\'olive', searchable: true },
        { raw_text: 'Sel & poivre', searchable: true },
      ])
    })
  })

  it('ne retouche rien la seconde fois', async () => {
    await inRolledBackTransaction(async () => {
      await legacyRecipe([{ text: 'Verse l&#39;huile.<br>', duration_min: 1 }])
      await legacyRecipe([])
      expect(await repair()).toBeGreaterThanOrEqual(2)
      expect(await repair()).toBe(0)
    })
  })
})
