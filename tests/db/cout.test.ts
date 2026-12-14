/**
 * Ce que la migration 0384 doit tenir : le coût réel d'une session, par la banque (plan Cuisiner, voie courses, C8a
 * et C8b ; spec § 13 ; K15). Les opérations « Courses » viennent du Budget par deux fonctions aux signatures figées
 * (plan Cuisiner § 8) ; tant qu'il ne les livre pas, elles ne rendent rien. Ici, un faux Budget les remplace dans
 * la transaction du cas, annulée à la fin : le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type SessionState } from './helpers/courses'
import { connexion } from './helpers/pg'

const NOW = new Date('2026-11-20T12:00:00Z')
const daysAgo = (days: number) => new Date(NOW.getTime() - days * 86_400_000)
const parisDay = (date: Date) => date.toLocaleDateString('sv-SE', { timeZone: 'Europe/Paris' })

let sam: Actor
let neighbour: Actor
let owner: pg.Client

type Result = { status: string; [field: string]: unknown }
type Candidate = { operation_id: string; day: string; merchant_code: string; amount_cents: number }

/** Joue `body` dans une transaction annulée à la fin, à l'heure `NOW`. */
const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await owner.query(`select set_config('popote.maintenant', $1, true)`, [NOW.toISOString()])
    await body()
  } finally {
    await owner.query('rollback')
  }
}

/**
 * Le Budget, tel que le plan Cuisiner § 8 l'attend : ses opérations rangées « Courses », depuis `p_since` (jour de
 * Paris), sans celles déjà rattachées, les plus récentes d'abord ; et l'existence d'une opération du foyer.
 */
async function fakeBudget() {
  await owner.query(`create temp table fake_operation (household_id uuid, operation_id uuid, day date,
                       merchant_code text, amount_cents int) on commit drop`)
  await owner.query(`
    create or replace function private.operations_de_courses_candidates(p_household uuid, p_since timestamptz,
                                                                        p_limit int)
    returns table (operation_id uuid, day date, merchant_code text, amount_cents int)
    language sql stable set search_path = '' as $$
      select o.operation_id, o.day, o.merchant_code, o.amount_cents
        from pg_temp.fake_operation o
       where o.household_id = p_household and o.day >= (p_since at time zone 'Europe/Paris')::date
         and not exists (select 1 from public.cook_cost_link k where k.operation_id = o.operation_id)
       order by o.day desc, o.operation_id
       limit p_limit
    $$`)
  await owner.query(`
    create or replace function private.operation_de_courses_existe(p_household uuid, p_operation uuid)
    returns boolean
    language sql stable set search_path = '' as $$
      select exists (select 1 from pg_temp.fake_operation o
                      where o.household_id = p_household and o.operation_id = p_operation)
    $$`)
}

/** Une opération « Courses » du foyer, ce jour-là (un jour de Paris) ; rend son identifiant. */
async function operation(household: string, day: Date, cents: number, merchant = 'supermarche_du_port') {
  const id = crypto.randomUUID()
  await owner.query(
    `insert into pg_temp.fake_operation values ($1, $2, $3, $4, $5)`, [household, id, parisDay(day), merchant, cents])
  return id
}

/** Une session dont le menu est validé à `start`, close à `end` et pour ce jour (« C'est pour dimanche ») s'ils
 * sont dits. */
async function session(household: string, state: SessionState, menu: { recipe: string; servings: number;
  dropped?: boolean }[], start: Date, end?: Date, day?: string) {
  const id = await addSession(owner, household, state, menu, start)
  await owner.query('update public.cook_session set menu_validated_at = $2, ended_at = $3, day = $4 where id = $1',
    [id, start, end ?? null, day ?? null])
  return id
}

/** Une ligne cochée à cette heure : celle d'un aliment, ou une ligne ajoutée à la main. */
async function checked(household: string, at: Date, food: { id: string } | { label: string }) {
  const key = 'id' in food ? `food:${food.id}` : null
  await owner.query(
    `insert into public.shopping_line (household_id, line_key, food_id, label, detached, detached_amount,
                                       detached_unit, taken, checked_at)
     values ($1, coalesce($2::text, private.cuisiner_cle_d_un_libelle($4::text)), $3::uuid, $4, $3::uuid is null,
             case when $3::uuid is null then 1 end, case when $3::uuid is null then 'piece' end,
             '[{"amount": 1, "unit": "piece"}]', $5)`,
    [household, key, 'id' in food ? food.id : null, 'id' in food ? 'un aliment' : food.label, at])
}

/** Appelle comme le client : rôle `authenticated`, `auth.uid()` = cette personne. */
async function asClient<T = Result>(person: string, sql: string, parameters: unknown[] = []): Promise<T> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query(sql, parameters)
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

const candidates = (session: string, person = sam.userId) =>
  asClient<Result & { items: Candidate[] }>(person, 'select public.cuisiner_candidats_au_cout($1) as result',
    [session])
const link = (session: string, operation: string, chosen: string | null = null, person = sam.userId) =>
  asClient(person, 'select public.cuisiner_rattache_une_operation($1, $2, $3) as result',
    [session, operation, chosen])
const refuse = (session: string, operation: string, person = sam.userId) =>
  asClient(person, 'select public.cuisiner_refuse_une_operation($1, $2) as result', [session, operation])
const cost = (session: string, person = sam.userId) =>
  asClient(person, 'select public.cuisiner_cout_de_la_session($1) as result', [session])

let rice: string
let leek: string
let riceRecipe: string
let leekRecipe: string

beforeAll(async () => {
  sam = await makeActor('sam-cout-0384')
  neighbour = await makeActor('voisin-cout-0384')
  owner = await connexion()
  rice = await addFood(owner, 'Riz du banc du coût')
  leek = await addFood(owner, 'Poireau du banc du coût')
  riceRecipe = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
  leekRecipe = await addRecipe(owner, sam.householdId, [{ food: leek, qty: 2 }])
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId])
    check(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.query('delete from public.recipe where id = any($1)', [[riceRecipe, leekRecipe]])
  await owner.query('delete from public.food where id = any($1)', [[rice, leek]])
  await owner.end()
})

describe('sans le Budget (§ 8)', () => {
  it('aucune opération n’est proposée, aucune ne se rattache ni ne se refuse', rolledBack(async () => {
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(1))
    const unknown = crypto.randomUUID()

    expect(await candidates(tonight)).toEqual({ status: 'ok', items: [] })
    expect(await link(tonight, unknown)).toEqual({ status: 'operation_introuvable' })
    expect(await refuse(tonight, unknown)).toEqual({ status: 'operation_introuvable' })
    expect(await cost(tonight)).toEqual({ status: 'ok', cents_per_part: null, approximate: false })
  }))
})

describe('les opérations proposées (§ 13)', () => {
  it('au plus trois, les plus récentes, depuis le menu validé', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(5))
    await operation(sam.householdId, daysAgo(6), 1000)
    const kept = [
      await operation(sam.householdId, daysAgo(0), 6180, 'supermarche_du_port'),
      await operation(sam.householdId, daysAgo(1), 2400, 'primeur'),
      await operation(sam.householdId, daysAgo(2), 1500, 'boulangerie'),
    ]
    await operation(sam.householdId, daysAgo(3), 900)
    await operation(neighbour.householdId, daysAgo(0), 7000)

    const { items } = await candidates(tonight)

    expect(items.map(item => item.operation_id)).toEqual(kept)
    expect(items[0]).toEqual({ operation_id: kept[0], day: parisDay(daysAgo(0)),
      merchant_code: 'supermarche_du_port', amount_cents: 6180 })
  }))

  it('« Non » sort l’opération de la question de cette session seulement', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(3))
    const sunday = await session(sam.householdId, 'menu', [{ recipe: leekRecipe, servings: 2 }], daysAgo(3))
    const refused = await operation(sam.householdId, daysAgo(0), 6180)
    const older = await operation(sam.householdId, daysAgo(1), 2400)
    for (const day of [2, 2, 2]) await operation(sam.householdId, daysAgo(day), 100)

    expect(await refuse(tonight, refused)).toEqual({ status: 'ok' })
    expect(await refuse(tonight, refused)).toEqual({ status: 'ok' })

    const asked = (await candidates(tonight)).items.map(item => item.operation_id)
    expect(asked).not.toContain(refused)
    expect(asked).toHaveLength(3)
    expect(asked[0]).toBe(older)
    expect((await candidates(sunday)).items.map(item => item.operation_id)).toContain(refused)
  }))

  it('une session annulée ne demande rien', rolledBack(async () => {
    await fakeBudget()
    const cancelled = await session(sam.householdId, 'cancelled', [{ recipe: riceRecipe, servings: 4 }], daysAgo(3))
    await operation(sam.householdId, daysAgo(0), 6180)

    expect(await candidates(cancelled)).toEqual({ status: 'ok', items: [] })
    expect(await link(cancelled, await operation(sam.householdId, daysAgo(0), 100)))
      .toEqual({ status: 'session_etat_incompatible', state: 'cancelled' })
  }))
})

describe('« Oui » : une opération n’est rattachée qu’à une session (§ 13)', () => {
  it('rattache, rend le coût par part, et se rejoue sans rien écrire de plus', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'ready', [{ recipe: riceRecipe, servings: 4 },
      { recipe: leekRecipe, servings: 6 }], daysAgo(2))
    await checked(sam.householdId, daysAgo(1), { id: rice })
    const paid = await operation(sam.householdId, daysAgo(1), 6180)

    const first = await link(tonight, paid)

    expect(first).toEqual({ status: 'ok', session_id: tonight, cents_per_part: 618, approximate: false })
    expect(await link(tonight, paid)).toEqual(first)
    const { rows } = await owner.query(
      'select session_id, linked_by, amount_cents, approximate from public.cook_cost_link where operation_id = $1',
      [paid])
    expect(rows).toEqual([{ session_id: tonight, linked_by: sam.userId, amount_cents: 6180, approximate: false }])
    expect((await candidates(tonight)).items).toEqual([])
  }))

  it('une opération rattachée à une session ne l’est pas à l’autre', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'ready', [{ recipe: riceRecipe, servings: 4 }], daysAgo(10),
      daysAgo(8))
    const sunday = await session(sam.householdId, 'shopping', [{ recipe: leekRecipe, servings: 2 }], daysAgo(1))
    const paid = await operation(sam.householdId, daysAgo(9), 6180)
    expect(await link(tonight, paid)).toMatchObject({ status: 'ok', session_id: tonight })

    expect(await link(sunday, paid)).toEqual({ status: 'operation_deja_rattachee' })
    expect(await link(tonight, paid, sunday)).toEqual({ status: 'operation_deja_rattachee' })
    await expect(owner.query(
      'insert into public.cook_cost_link (operation_id, session_id, amount_cents, approximate) values ($1, $2, 1, false)',
      [paid, sunday])).rejects.toMatchObject({ code: '23505' })
  }))

  it('deux sessions qui ont couru ensemble : « C’était pour dimanche, ou pour ce soir ? »', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(3),
      undefined, '2026-11-20')
    const sunday = await session(sam.householdId, 'menu', [{ recipe: leekRecipe, servings: 2 }], daysAgo(2),
      undefined, '2026-11-22')
    const paid = await operation(sam.householdId, daysAgo(1), 6180)

    expect(await link(tonight, paid)).toEqual({ status: 'session_a_preciser', sessions: [
      { id: tonight, day: '2026-11-20' }, { id: sunday, day: '2026-11-22' }] })
    expect(await link(tonight, paid, sunday)).toMatchObject({ status: 'ok', session_id: sunday,
      cents_per_part: 3090 })
    expect((await candidates(tonight)).items).toEqual([])
  }))

  it('ne demande pas laquelle à une session close avant l’achat, ni à celle qui l’a refusé', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(5))
    await session(sam.householdId, 'stored', [{ recipe: leekRecipe, servings: 2 }], daysAgo(5), daysAgo(3))
    await session(sam.householdId, 'cancelled', [{ recipe: leekRecipe, servings: 2 }], daysAgo(5))
    await session(sam.householdId, 'menu', [{ recipe: leekRecipe, servings: 2 }], daysAgo(0))
    const refusing = await session(sam.householdId, 'menu', [{ recipe: leekRecipe, servings: 2 }], daysAgo(4))
    const paid = await operation(sam.householdId, daysAgo(1), 6180)
    expect(await refuse(refusing, paid)).toEqual({ status: 'ok' })

    expect(await link(tonight, paid)).toMatchObject({ status: 'ok', session_id: tonight })
  }))

  it('ne rattache pas à une session qui n’a pas couru ce jour-là', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(5),
      undefined, '2026-11-20')
    const later = await session(sam.householdId, 'menu', [{ recipe: leekRecipe, servings: 2 }], daysAgo(0))
    const paid = await operation(sam.householdId, daysAgo(1), 6180)

    expect(await link(tonight, paid, later))
      .toEqual({ status: 'session_a_preciser', sessions: [{ id: tonight, day: '2026-11-20' }] })
  }))

  it('une opération hors des propositions de la session n’est pas rattachée', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(2))

    expect(await link(tonight, await operation(sam.householdId, daysAgo(3), 6180)))
      .toEqual({ status: 'operation_introuvable' })
    expect(await link(tonight, await operation(neighbour.householdId, daysAgo(0), 6180)))
      .toEqual({ status: 'operation_introuvable' })
    expect(await refuse(tonight, await operation(neighbour.householdId, daysAgo(0), 6180)))
      .toEqual({ status: 'operation_introuvable' })
  }))
})

describe('les courses par part (§ 13)', () => {
  it('payé ÷ parts retenues, toutes les opérations de la session, arrondi au centime', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'ready', [{ recipe: riceRecipe, servings: 3 },
      { recipe: leekRecipe, servings: 4, dropped: true }], daysAgo(2))
    await link(tonight, await operation(sam.householdId, daysAgo(1), 1000))
    await link(tonight, await operation(sam.householdId, daysAgo(0), 1001))

    expect(await cost(tonight)).toEqual({ status: 'ok', cents_per_part: 667, approximate: false })
  }))

  it('« environ » quand la sortie payée portait une ligne à la main', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'ready', [{ recipe: riceRecipe, servings: 4 }], daysAgo(3))
    await checked(sam.householdId, daysAgo(1), { id: rice })
    await checked(sam.householdId, daysAgo(1), { label: 'Éponges' })
    await checked(sam.householdId, daysAgo(2), { id: leek })

    expect(await link(tonight, await operation(sam.householdId, daysAgo(1), 6180)))
      .toMatchObject({ status: 'ok', approximate: true })
    expect(await cost(tonight)).toMatchObject({ approximate: true })
  }))

  it('« environ » quand la sortie payée portait aussi un article d’une autre session en cours', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'ready', [{ recipe: riceRecipe, servings: 4 }], daysAgo(3),
      daysAgo(1))
    await session(sam.householdId, 'menu', [{ recipe: riceRecipe, servings: 2 }], daysAgo(3))
    await checked(sam.householdId, daysAgo(2), { id: rice })
    const paid = await operation(sam.householdId, daysAgo(2), 6180)

    expect(await link(tonight, paid, tonight)).toMatchObject({ status: 'ok', approximate: true })
  }))

  it('pas « environ » quand la sortie ne portait que la session (une session close avant ne compte pas)', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'ready', [{ recipe: riceRecipe, servings: 4 }], daysAgo(3))
    await session(sam.householdId, 'stored', [{ recipe: riceRecipe, servings: 2 }], daysAgo(9), daysAgo(4))
    await checked(sam.householdId, daysAgo(1), { id: rice })
    await checked(sam.householdId, daysAgo(5), { label: 'Éponges' })

    expect(await link(tonight, await operation(sam.householdId, daysAgo(1), 6180)))
      .toMatchObject({ status: 'ok', approximate: false })
  }))
})

describe('le foyer et la parole (§ 13, critère 23)', () => {
  it('une session d’un autre foyer n’existe pas', rolledBack(async () => {
    await fakeBudget()
    const tonight = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(2))
    const paid = await operation(sam.householdId, daysAgo(1), 6180)
    const outsider = neighbour.userId

    expect(await candidates(tonight, outsider)).toEqual({ status: 'session_introuvable' })
    expect(await cost(tonight, outsider)).toEqual({ status: 'session_introuvable' })
    expect(await link(tonight, paid, null, outsider)).toEqual({ status: 'session_introuvable' })
    expect(await refuse(tonight, paid, outsider)).toEqual({ status: 'session_introuvable' })
    expect(await link(tonight, paid, await session(neighbour.householdId, 'menu',
      [{ recipe: riceRecipe, servings: 1 }], daysAgo(2)))).toEqual({ status: 'session_introuvable' })
  }))

  it('une opération rattachée chez un autre foyer n’y paraît pas', rolledBack(async () => {
    await fakeBudget()
    const ours = await session(sam.householdId, 'shopping', [{ recipe: riceRecipe, servings: 4 }], daysAgo(2))
    const paid = await operation(sam.householdId, daysAgo(1), 6180)
    expect(await link(ours, paid)).toMatchObject({ status: 'ok' })
    const theirs = await session(neighbour.householdId, 'shopping', [{ recipe: riceRecipe, servings: 2 }],
      daysAgo(2))

    expect(await link(theirs, paid, null, neighbour.userId)).toEqual({ status: 'operation_introuvable' })
  }))

  it('aucune lecture de l’assistant ne porte le coût d’une cuisine, et seul le budget porte un montant', async () => {
    const { rows } = await owner.query(
      `select p.proname, p.prosrc ~* 'cook_cost_link' as reads_cook_cost, p.prosrc ~* 'cents' as speaks_money
         from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'public' and p.proname like 'ia\\_lit\\_%'`)

    expect(rows.length).toBeGreaterThan(0)
    expect(rows.filter(row => row.reads_cook_cost)).toEqual([])
    // Le budget répond à une question d'argent (plan 0.5 IA, I5b ; socle § 7.2 : un montant seulement s'il est nécessaire).
    expect(rows.filter(row => row.speaks_money).map(row => row.proname)).toEqual(['ia_lit_le_budget'])
  })
})
