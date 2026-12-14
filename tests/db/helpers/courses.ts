/** Les aides des bancs de la liste de courses : un aliment, une recette, une session et son menu. */
import type pg from 'pg'

export type SessionState = 'menu' | 'shopping' | 'ready' | 'cooking' | 'paused' | 'to_store' | 'stored' | 'stopped'
  | 'cancelled'
export type Ingredient = { food?: string | null; qty?: number | null; unit?: string | null; grams?: number | null;
  state?: string | null; text?: string; confidence?: number | null }

const PATH_FROM_MENU: Record<SessionState, SessionState[]> = {
  menu: [], shopping: ['shopping'], ready: ['ready'], cooking: ['ready', 'cooking'],
  paused: ['ready', 'cooking', 'paused'], to_store: ['ready', 'cooking', 'to_store'],
  stored: ['ready', 'cooking', 'to_store', 'stored'], stopped: ['ready', 'cooking', 'stopped'],
  cancelled: ['cancelled'],
}

export async function addFood(owner: pg.Client, name: string, subgroup: string | null = null,
  group: string | null = null) {
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name, ciqual_group, ciqual_subgroup)
     values ('ciqual', $1, $2, $3, $4) returning id`,
    [`banc-courses-${crypto.randomUUID()}`, name, group, subgroup])
  return rows[0].id as string
}

export async function addRecipe(owner: pg.Client, household: string | null, ingredients: Ingredient[],
  yieldServings: number | null = 4) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, owner_household_id, yield_servings, source_url)
     values ('Recette du banc des courses', $1, $2, $3, $4) returning id`,
    [household ? 'manuelle' : 'importee', household, yieldServings,
      household ? null : `https://exemple.test/banc-courses-${crypto.randomUUID()}`])
  const recipe = rows[0].id as string
  for (const [ordinal, line] of ingredients.entries())
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference, state,
                                            confidence)
       values ($1, $2, $3, $4, $5, $6, $7, $8, $9)`,
      [recipe, ordinal, line.text ?? 'un ingrédient', line.food ?? null, line.qty ?? null, line.unit ?? null,
        line.grams ?? null, line.state ?? null, line.confidence ?? null])
  return recipe
}

/** Une session du foyer menée jusqu'à `state` par les transitions permises, avec son menu. */
export async function addSession(owner: pg.Client, household: string, state: SessionState,
  menu: { recipe: string; servings: number; dropped?: boolean; title?: string }[], createdAt = new Date()) {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, created_on, created_at)
     values (gen_random_uuid(), $1, 4, current_date, $2) returning id`, [household, createdAt])
  const session = rows[0].id as string
  for (const [position, { recipe, servings, dropped, title }] of menu.entries())
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position, dropped_at)
       values ($1, $2, $3, $4, $5, $6)`,
      [session, recipe, title ?? null, servings, position + 1, dropped ? new Date() : null])
  for (const next of PATH_FROM_MENU[state])
    await owner.query('update public.cook_session set state = $2 where id = $1', [session, next])
  return session
}
