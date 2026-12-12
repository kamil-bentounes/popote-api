import type pg from 'pg'

export const PLAN_VERSION = '0123456789abcdef0123456789abcdef'

/** Un plan sans solution, posé comme le pose le travailleur : la session le désigne comme son plan courant. */
export async function setCurrentPlan(owner: pg.Client, session: string, version: string = PLAN_VERSION) {
  const { rows } = await owner.query(
    `insert into public.cook_plan (session_id, household_id, version, inputs_epoch, chain_gap, steps, phrases,
                                   no_plan_reason)
     select s.id, s.household_id, $2, s.inputs_epoch, 2, '[]', '[]', 'not_found'
       from public.cook_session s where s.id = $1
     returning id`, [session, version])
  const plan = rows[0].id as string
  await owner.query('update public.cook_session set plan_version = $2, current_plan_id = $3 where id = $1',
    [session, version, plan])
  return plan
}
