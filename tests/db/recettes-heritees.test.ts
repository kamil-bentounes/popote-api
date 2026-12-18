/**
 * Ce que les migrations 0660, 0722, 0783 et 0909 doivent tenir : les recettes reprises telles quelles de l'ancienne appli
 * se lisent comme celles qu'écrit la nouvelle. Une recette sans étape n'a ni temps actif ni plan, et les textes n'ont
 * plus d'apostrophe encodée ni de `<br>` laissés par les sites, ni les abréviations, les mots doublés et les titres
 * en capitales des sites ; « se congèle » se déduit comme à l'ingestion.
 *
 * `private.repare_les_recettes_heritees()` touche toute la base : chaque cas joue dans une transaction annulée,
 * qui ne voit que ses recettes et ne laisse rien derrière elle.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import type pg from 'pg'
import { connexion } from './helpers/pg'
import { seCongele } from '../../worker/src/ingere'
import type { IngredientPret } from '../../worker/src/ingere'

let owner: pg.Client

beforeAll(async () => {
  owner = await connexion()
})

afterAll(async () => {
  await owner.end()
})

/** Une recette du catalogue telle que l'ancienne appli l'a laissée ; ses lignes sont sûres, donc gardées (0006). */
async function legacyRecipe(
  steps: { text: string; duration_min: number | null }[],
  lines: (string | { text: string; qty: number; grams: number | null })[] = [],
  title = 'Banc 0660',
) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, yield_servings, plannable, active_time_min, source_url)
     values ($1, 'importee', 2, true, 0, 'https://exemple.test/' || gen_random_uuid()) returning id`, [title])
  const id = rows[0].id as string
  for (const [ordinal, step] of steps.entries())
    await owner.query(
      `insert into public.recipe_step (recipe_id, ordinal, text, duration_min, load_type, confidence)
       values ($1, $2, $3, $4, 'actif', 0.9)`,
      [id, ordinal + 1, step.text, step.duration_min])
  for (const [ordinal, line] of lines.entries()) {
    const { text, qty, grams } = typeof line === 'string' ? { text: line, qty: null, grams: null } : line
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, qty, grams_reference, confidence)
       values ($1, $2, $3, $4, $5, 0.9)`,
      [id, ordinal + 1, text, qty, grams])
  }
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
      const steps = await owner.query(
        'select text from public.recipe_step where recipe_id = $1 order by ordinal', [id])
      expect(steps.rows.map((r) => r.text)).toEqual(['Verse l\'huile.', 'Mixe puis sers l\'ensemble.'])
      const lines = await owner.query(
        `select raw_text, comparable_text = public.nom_cherchable(raw_text) as searchable
           from public.recipe_ingredient where recipe_id = $1 order by ordinal`, [id])
      expect(lines.rows).toEqual([
        { raw_text: '1 c. à soupe  Huile d\'olive', searchable: true },
        { raw_text: 'Sel & poivre', searchable: true },
      ])
    })
  })

  it('les lignes disent leurs nombres, leurs mesures et leurs mots en entier, une fois chacun', async () => {
    await inRolledBackTransaction(async () => {
      const id = await legacyRecipe(
        [
          { text: 'Mélanger la sauce sauce worcestershire, puis faites-le cuire cuire 2 minutes.', duration_min: 2 },
          { text: 'Verser l’agar agar (si si du poivre !) jusqu’au « tap tap ».', duration_min: 1 },
          { text: 'Vous vous pouvez arroser : vous vous régalerez.', duration_min: 1 },
        ],
        [
          { text: '0 5 jus citron', qty: 0, grams: null },
          { text: '1 5 kg châtaigne', qty: 1, grams: 1000 },
          '1/4 gou. Ail',
          '2 gou. Ail Bio',
          'quelque pincée poivre',
          "quelque filet huile d'olive",
          '1 c à c sel',
          '2 c à s miel',
          '400 g de lieu noir noir',
          '1 tête Tête de brocoli',
          "2 g d'agar agar",
        ])
      await repair()
      const lines = await owner.query(
        `select raw_text, qty::float as qty, grams_reference::float as grams
           from public.recipe_ingredient where recipe_id = $1 order by ordinal`, [id])
      expect(lines.rows.map((r) => r.raw_text)).toEqual([
        '0,5 jus citron',
        '1,5 kg châtaigne',
        "1/4 gousse d'ail",
        "2 gousses d'ail Bio",
        'quelques pincées de poivre',
        "quelques filets d'huile d'olive",
        '1 c. à café sel',
        '2 c. à soupe miel',
        '400 g de lieu noir',
        '1 tête Tête de brocoli',
        "2 g d'agar agar",
      ])
      expect(lines.rows.slice(0, 2)).toMatchObject([{ qty: 0.5, grams: null }, { qty: 1.5, grams: 1500 }])
      const steps = await owner.query(
        'select text from public.recipe_step where recipe_id = $1 order by ordinal', [id])
      expect(steps.rows.map((r) => r.text)).toEqual([
        'Mélanger la sauce worcestershire, puis faites-le cuire 2 minutes.',
        'Verser l’agar agar (si si du poivre !) jusqu’au « tap tap ».',
        'Vous pouvez arroser : vous vous régalerez.',
      ])
    })
  })

  it('les titres s’écrivent comme une phrase, avec leurs ligatures et leurs accents', async () => {
    await inRolledBackTransaction(async () => {
      const titles = [
        'LASAGNES SANS GLUCIDES (PROTÉINÉES)',
        'Boeuf bourguignon aux oeufs',
        'L\'Oeuf mimosa',
        'Tiramitsu',
        'Poelée épicée de topinambours',
        'Buche biscuit chocolat, ganache montee ivoire',
        'Gateau à l\'eau (sans oeuf)',
        'Tarte salée ( courgettes, lardons )',
        'Poulet à la mexicaine, quand l\' grand-frère est de passage !',
      ]
      const ids = []
      for (const title of titles) ids.push(await legacyRecipe([], [], title))
      const household = await owner.query(`insert into public.household (name) values ('Banc 0722') returning id`)
      const own = await owner.query(
        `insert into public.recipe (title, origin, yield_servings, owner_household_id)
         values ('BOEUF DE MAMIE', 'importee', 2, $1) returning id`, [household.rows[0].id])
      await repair()
      const { rows } = await owner.query(
        'select title from public.recipe where id = any($1) order by array_position($1, id)', [ids])
      expect(rows.map((r) => r.title)).toEqual([
        'Lasagnes sans glucides (protéinées)',
        'Bœuf bourguignon aux œufs',
        'L\'Œuf mimosa',
        'Tiramisu',
        'Poêlée épicée de topinambours',
        'Bûche biscuit chocolat, ganache montée ivoire',
        'Gâteau à l\'eau (sans œuf)',
        'Tarte salée (courgettes, lardons)',
        'Poulet à la mexicaine, quand le grand-frère est de passage !',
      ])
      const kept = await owner.query('select title from public.recipe where id = $1', [own.rows[0].id])
      expect(kept.rows[0].title).toBe('BOEUF DE MAMIE')
    })
  })

  // Le filtre « Se congèle » ne trouvait aucune recette du catalogue recopié : l'ingestion seule le déduisait.
  it('une recette du catalogue reçoit « se congèle » par la règle de l’ingestion', async () => {
    const recipes: [string, string[]][] = [
      ['Soupe de potiron', ['500 g de potiron']],
      ['VELOUTÉ DE CAROTTES', []],
      ['Parmentier', ['1 kg de purée de pommes de terre']],
      ['Salade de lentilles', ['200 g de lentilles']],
      ['Gratin de courgettes', ['3 c. à soupe de mayonnaise']],
      ['Poulet, sauce froide', ['20 cl de crème fraîche']],
      ['Tarte aux pommes', ['4 pommes']],
      ['Yaourts maison', ['1 l de lait']],
      ['Spritz à la clémentine', ['3 c. à soupe de sucre', '2 cuillères à soupe de sirop']],
    ]
    await inRolledBackTransaction(async () => {
      const ids = []
      for (const [title, lines] of recipes) ids.push(await legacyRecipe([], lines, title))
      await repair()
      const { rows } = await owner.query(
        'select freezable from public.recipe where id = any($1) order by array_position($1, id)', [ids])
      const freezable = rows.map((r) => r.freezable)
      expect(freezable).toEqual([true, true, true, false, false, false, null, null, null])
      expect(freezable).toEqual(recipes.map(([title, lines]) =>
        seCongele(title, lines.map((raw_text) => ({ raw_text }) as IngredientPret))))
    })
  })

  it('« se congèle » déjà dit, ou d’une recette d’un foyer, ne change pas', async () => {
    await inRolledBackTransaction(async () => {
      const said = await legacyRecipe([], [], 'Soupe froide de concombre')
      await owner.query('update public.recipe set freezable = false where id = $1', [said])
      const household = await owner.query(`insert into public.household (name) values ('Banc 0783') returning id`)
      const own = await owner.query(
        `insert into public.recipe (title, origin, yield_servings, owner_household_id)
         values ('Soupe de mamie', 'importee', 2, $1) returning id`, [household.rows[0].id])
      await repair()
      const { rows } = await owner.query(
        'select freezable from public.recipe where id = any($1) order by array_position($1, id)',
        [[said, own.rows[0].id]])
      expect(rows.map((r) => r.freezable)).toEqual([false, null])
    })
  })

  // La règle de 0783 lisait « soupe » dans « c. à soupe » : 13 recettes du catalogue se disaient « se congèle ».
  it('0909 efface les « se congèle » que seule la cuillère à soupe disait, et eux seuls', async () => {
    const rule0783 = readFileSync('supabase/migrations/0783_le_catalogue_herite_dit_s_il_se_congele.sql', 'utf8')
      .match(/create function private\.deduit_se_congele[\s\S]*?\$\$;/)![0]
      .replace('create function', 'create or replace function')
    const migration0909 = readFileSync('supabase/migrations/0909_la_cuillere_a_soupe_ne_fait_pas_une_soupe.sql', 'utf8')
    await inRolledBackTransaction(async () => {
      await owner.query(rule0783)
      const spoonOnly = await legacyRecipe([], ['3 c. à soupe de sucre'], 'Spritz à la clémentine')
      const realSoup = await legacyRecipe([], ['1 c. à soupe d’huile'], 'Soupe de potiron')
      const saidOtherwise = await legacyRecipe([], ['1 c. à soupe de sucre'], 'Tarte fine')
      const saidWithoutRule = await legacyRecipe([], [], 'Cake marbré')
      await repair()
      await owner.query('update public.recipe set freezable = false where id = $1', [saidOtherwise])
      await owner.query('update public.recipe set freezable = true where id = $1', [saidWithoutRule])
      const household = await owner.query(`insert into public.household (name) values ('Banc 0909') returning id`)
      const copy = (await owner.query(
        `insert into public.recipe (title, origin, yield_servings, owner_household_id, freezable)
         values ('Spritz de mamie', 'manuelle', 2, $1, true) returning id`, [household.rows[0].id])).rows[0].id
      await owner.query(
        `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, confidence)
         values ($1, 1, '2 c. à soupe de sirop', 0.9)`, [copy])
      const ids = [spoonOnly, realSoup, saidOtherwise, saidWithoutRule, copy]
      const freezable = async () => (await owner.query(
        'select freezable from public.recipe where id = any($1) order by array_position($1, id)', [ids]))
        .rows.map((r) => r.freezable)
      expect(await freezable()).toEqual([true, true, false, true, true])

      await owner.query(migration0909)

      expect(await freezable()).toEqual([null, true, false, true, null])
      expect(await repair()).toBe(0)
    })
  })

  it('ne retouche rien la seconde fois', async () => {
    await inRolledBackTransaction(async () => {
      await legacyRecipe([{ text: 'Verse l&#39;huile.<br>', duration_min: 1 }])
      await legacyRecipe([], [], 'Soupe de potiron')
      await legacyRecipe(
        [], ['1 c à s miel', '2 gou. Ail', { text: '1 5 kg châtaigne', qty: 1, grams: 1000 }], 'Boeuf Tiramitsu')
      expect(await repair()).toBeGreaterThanOrEqual(5)
      expect(await repair()).toBe(0)
    })
  })
})
