import { describe, it, expect, beforeAll, afterAll } from 'vitest'
import { makeActor, admin, type Actor } from './helpers/db'

/**
 * 0.4ter F3b : le client Supabase d'une personne partie reste ouvert (son jeton vaut jusqu'à son échéance) ;
 * il ne corrige plus le catalogue partagé, qu'il corrigeait tant qu'elle avait un foyer. Le balayage de
 * toutes les tables est dans `tests/integration/test_sans_foyer.py`.
 */
let partante: Actor
let restante: string
let recette: string
let etape: string

beforeAll(async () => {
  partante = await makeActor('partante')
  const a = admin()
  const { data: u, error: ue } = await a.auth.admin.createUser({
    email: `restante-${Date.now()}-${Math.random().toString(36).slice(2)}@test.local`, email_confirm: true,
  })
  if (ue) throw ue
  restante = u.user.id
  const { error: pe } = await a.from('user_profile')
    .insert({ id: u.user.id, household_id: partante.householdId, display_name: 'Sam' })
  if (pe) throw pe

  const { data: r, error: re } = await a.from('recipe')
    .insert({ source_url: `https://x/${Date.now()}-${Math.random()}`, title: 'Riz du catalogue' })
    .select('id, owner_household_id').single()
  if (re) throw re
  expect(r.owner_household_id).toBeNull()
  recette = r.id
  const { data: s, error: se } = await a.from('recipe_step')
    .insert({ recipe_id: recette, ordinal: 1, text: 'Rincer', duration_min: 2, confidence: 0.4 })
    .select('id').single()
  if (se) throw se
  etape = s.id
})

/** Le banc partage la base locale : il rend ce qu'il a semé. Les comptes emportent profil, ligne de départ et
    mail en file (sinon pris par le banc de la file d'envoi), puis le foyer vidé ; l'étape part avec sa recette. */
afterAll(async () => {
  const rendre = (quoi: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${quoi} : ${error.message}`)
  }
  rendre('la recette', (await admin().from('recipe').delete().eq('id', recette)).error)
  for (const id of [partante.userId, restante])
    rendre(`le compte ${id}`, (await admin().auth.admin.deleteUser(id)).error)
  rendre('le foyer', (await admin().from('household').delete().eq('id', partante.householdId)).error)
})

async function corrige(titre: string, minutes: number) {
  const recipe = await partante.client.from('recipe').update({ title: titre }).eq('id', recette).select('id')
  const step = await partante.client.from('recipe_step').update({ duration_min: minutes }).eq('id', etape)
    .select('id')
  return { recipe, step }
}

describe('une personne partie ne corrige plus le catalogue', () => {
  it('tant qu\'elle a un foyer, elle le corrige', async () => {
    const { recipe, step } = await corrige('Riz corrigé', 3)
    expect(recipe.error).toBeNull()
    expect(recipe.data).toHaveLength(1)
    expect(step.error).toBeNull()
    expect(step.data).toHaveLength(1)
  })

  it('après son départ, son client ouvert ne touche plus rien', async () => {
    const { data, error } = await partante.client.rpc('quitte_le_foyer')
    expect(error).toBeNull()
    expect(data[0].issue).toBe('ok')

    const { recipe, step } = await corrige('Riz détourné', 99)
    expect(recipe.data ?? []).toHaveLength(0)
    expect(step.data ?? []).toHaveLength(0)
    const { data: apres } = await admin().from('recipe').select('title').eq('id', recette).single()
    expect(apres!.title).toBe('Riz corrigé')
    const { data: etapeApres } = await admin().from('recipe_step').select('duration_min').eq('id', etape).single()
    expect(Number(etapeApres!.duration_min)).toBe(3)
  })
})
