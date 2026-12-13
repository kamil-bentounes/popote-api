import { describe, it, expect, beforeAll } from 'vitest'
import { createClient } from '@supabase/supabase-js'
import { makeActor, admin, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

let alice: Actor
beforeAll(async () => {
  alice = await makeActor('alice-rgpd')
  const { error } = await alice.client.from('nutrition_target').insert({
    user_profile_id: alice.userId,
    kcal: 2000, protein_g: 150, fiber_g: 30, carb_g: 200, fat_g: 60,
  })
  expect(error).toBeNull()
})

describe('RGPD', () => {
  it("exporte les données du foyer, et rien d'autre", async () => {
    const { data, error } = await alice.client.rpc('export_my_data')
    expect(error).toBeNull()
    expect(data.household.id).toBe(alice.householdId)
    expect(data.nutrition_targets.length).toBeGreaterThanOrEqual(1)
    expect(data.profiles.every((p: any) => p.household_id === alice.householdId)).toBe(true)
  })

  it("n'oublie aucune table de données de foyer", async () => {
    // Ce test existe pour une raison précise : l'export a déjà pris du retard
    // sur le schéma une fois. Il doit échouer le jour où l'on ajoute une table
    // de classe C sans l'ajouter à `export_my_data`.
    const { data: tables } = await admin().rpc('tables_de_foyer')
    const { data: exporte } = await alice.client.rpc('export_my_data')
    const cles = new Set(Object.keys(exporte))

    // Correspondance table → clé de l'export. Le pluriel est celui du JSON.
    const attendu: Record<string, string> = {
      household: 'household', user_profile: 'profiles',
      nutrition_target: 'nutrition_targets', invitation: 'invitations',
      llm_usage: 'llm_usage', cycle: 'cycles', cycle_recipe: 'cycle_recipes',
      store: 'stores', aisle_order: 'aisle_order', shopping_item: 'shopping_items',
      shopping_trip: 'shopping_trips', shopping_habit: 'shopping_habits',
      session_task: 'session_tasks', session_appliance: 'session_appliances',
      duration_observation: 'duration_observations', portion: 'portions',
      portion_event: 'portion_events', meal_slot: 'meal_slots',
      meal_extra: 'meal_extras', frequent_food: 'frequent_foods',
      stock_item: 'stock_items', recipe: 'recipes',
      session_convive: 'session_convives',
      // Budget, lot 1
      compte: 'comptes', revenu: 'revenus', regle_partage: 'regles_partage',
      // Budget, lot 2
      charge: 'charges', charge_participant: 'charge_participants',
      depense: 'depenses', depense_part: 'depense_parts',
      // Budget, lot 3
      enveloppe: 'enveloppes', poche_epargne: 'poches_epargne',
      releve_annuel: 'releves_annuels',
      poche_poste: 'poche_postes', versement_epargne: 'versements_epargne',
      // Budget refait (0097)
      saisie: 'saisies', facture: 'factures', cloture: 'clotures',
      cloture_choix: 'cloture_choix',
      // L'aide intégrée (0118)
      aide_signalement: 'aide_signalements',
      // Nos aliments (0124)
      aliment: 'aliments',
      // Le Budget neuf (0157)
      budget_plan: 'budget_plans', budget_seat: 'budget_seats', budget_charge: 'budget_charges',
      // La baseline du plan accepté (0162)
      budget_plan_baseline: 'budget_plan_baselines',
      // Le mois gelé (0163)
      budget_month: 'budget_months', budget_transfer: 'budget_transfers',
      budget_transfer_deduction: 'budget_transfer_deductions',
      // Le coussin (0165)
      budget_cushion: 'budget_cushions',
      // Les propositions (0166)
      budget_proposal: 'budget_proposals',
      // Les règles retenues du classement (0170)
      budget_label_rule: 'budget_label_rules',
      // Les consentements de la banque (0172)
      budget_bank_connection: 'budget_bank_connections', budget_bank_authorization: 'budget_bank_authorizations',
      // Les opérations lues (0176)
      budget_operation: 'budget_operations',
      // Les réponses à « C'est le tien ? » (0211)
      budget_transfer_claim: 'budget_transfer_claims',
      // Les avances (0212) ; leurs lignes suivent l'avance, exportées sous `budget_advance_lines`.
      budget_advance: 'budget_advances',
      // Les points du mois (0214)
      budget_review: 'budget_reviews',
      // Les réglages et les totaux des mois purgés (0220)
      budget_setting: 'budget_settings', budget_month_total: 'budget_month_totals',
      // Les restes du mois (0221)
      budget_leftover: 'budget_leftovers',
      // Les parts reprises du reste (0222)
      budget_leftover_share: 'budget_leftover_shares',
      // La cuisine du foyer (0293)
      household_kitchen: 'household_kitchens', household_appliance: 'household_appliances',
      // Les suggestions de charge perso (0218) : on n'exporte que les siennes.
      budget_personal_charge_suggestion: 'budget_personal_charge_suggestions',
      // Ce que le foyer garde de ses recettes (0261)
      recipe_preference: 'recipe_preferences', household_recipe_override: 'household_recipe_overrides',
      household_container_weight: 'household_container_weights', cook_quota: 'cook_quotas',
      // La session de cuisine (0330) ; ses recettes, cuisiniers et appareils la suivent sous leurs propres clés.
      cook_session: 'cook_sessions', cook_job: 'cook_jobs', cook_plan: 'cook_plans',
      // La semaine (0271)
      meal_fill_setting: 'meal_fill_settings', week_operation: 'week_operations',
      part_fate_pending: 'part_fates_pending', portion_taken_notice: 'portion_taken_notices',
      // Ce que le foyer garde de ses recettes (0261)
      recipe_preference: 'recipe_preferences', household_recipe_override: 'household_recipe_overrides',
      household_container_weight: 'household_container_weights', cook_quota: 'cook_quotas',
      // Le brouillon d'une recette lue, à la personne (0262)
      recipe_draft: 'recipe_drafts',
      // Le ticket lu, à relire (0352)
      receipt_draft: 'receipt_drafts',
      // Ce que le foyer apprend (0266)
      household_declared_weight: 'household_declared_weights', household_term_food: 'household_term_foods',
      // Les saisies de repas (0230)
      meal_entry: 'meal_entries',
      // Les gestes de la fiche d'un plat (0283)
      portion_gesture: 'portion_gestures',
      // Les « Fini » de la feuille d'un produit (0453)
      product_finish: 'product_finishes',
      // Ce que les lignes de repas ont pris au stock (0454)
      meal_line_stock: 'meal_line_stocks',
      // Les habitudes (0241)
      habit: 'habits',
      // La liste du foyer (0370) ; remplacements et « Je les ai » suivent la session sous leurs propres clés.
      shopping_line: 'shopping_lines',
      // Ce que les sessions apprennent des durées (0398)
      cook_duration_sample: 'cook_duration_samples', household_step_duration: 'household_step_durations',
      // Les rallonges d'une cuisson et les réponses du foyer à leur proposition (0404)
      cook_extension: 'cook_extensions', cook_extension_decision: 'cook_extension_decisions',
    }

    const oubliees = (tables as { table_name: string }[])
      .map(t => t.table_name)
      // Ces deux-là n'ont pas de colonne household_id propre : elles suivent
      // leur parent, déjà exporté.
      .filter(t => !['session_task_recipe', 'session_task_dependency'].includes(t))
      // Liens d'invitation (0142) : une empreinte de jeton et des dates, aucun contenu de la personne ; ils
      // n'ont aucun droit et ne se lisent que par fonction. Leur place dans l'export se décide en 0.5.
      .filter(t => t !== 'invite_link')
      // Le quota de l'assistant (0310) : des montants sans contenu, la somme des appels que la section
      // `assistant_usage` de `GET /me/export`, servie par l'API, rend un par un (0325).
      .filter(t => !['ia_quota', 'ia_reservation'].includes(t))
      // Le cache de résultats (0314) : une copie de lectures que la personne a déjà, validées, dans ses recettes ;
      // il vit 10 minutes ou 30 jours et l'effacement l'emporte. Hors de l'export (0325).
      .filter(t => t !== 'ia_cache_resultat')
      // Le réglage de modèle (0315) : un préréglage, des noms de modèle et le journal de qui les a changés ;
      // un réglage du foyer, qui ne se lit que par l'API et reste hors de l'export (0325).
      .filter(t => !['ia_reglage_modele', 'ia_reglage_journal'].includes(t))
      // Les fils de l'assistant (0317) : la section `assistant_fils` de `GET /me/export`, servie par l'API, les
      // exporte avec leurs tours, leurs blocs et leurs messages (0325).
      .filter(t => t !== 'ia_fil')
      // Les faits de l'assistant (0324) : la section `assistant_faits` de `GET /me/export`, servie par l'API, exporte
      // ceux de la personne (0325) ; ceux du foyer sont des données du foyer, que cet export ne porte pas.
      .filter(t => t !== 'ia_fait')
      // Les « Jeté » réglés (0239) : des dates et un compte, pour l'annulation de 30 s ; ce qu'ils disent (la part
      // jetée, puis rendue, quand et par qui) est déjà dans `portion_events` (`jetee`, puis `remise`).
      .filter(t => t !== 'chore_resolution')
      .filter(t => !cles.has(attendu[t] ?? t))

    expect(oubliees, 'tables de foyer absentes de l’export').toEqual([])
  })

  it("exporte ses réglages de rappel et ses mails reçus, et SEULEMENT les siens (0127)", async () => {
    /* `rappel_reglage` et `rappel_envoye` portent `user_id`, pas `household_id` : `tables_de_foyer` ne les réclame pas,
       donc le test d'exhaustivité ci-dessus ne les verrait jamais manquer. Celui-ci les nomme. */
    const bob = await makeActor('bob-rgpd-rappels')
    const a = admin()
    /* Dans le MÊME foyer qu'Alice : c'est ce qui rend l'isolement utile à dire. */
    const { error: ep } = await a.from('user_profile').update({ household_id: alice.householdId }).eq('id', bob.userId)
    expect(ep).toBeNull()
    await alice.client.from('rappel_reglage').insert({ user_id: alice.userId, type: 'sortir_du_congelateur', actif: true })
    await bob.client.from('rappel_reglage').insert({ user_id: bob.userId, type: 'barquette_perime', actif: true })
    const envoyes = await a.from('rappel_envoye').insert([
      { user_id: alice.userId, type: 'sortir_du_congelateur', cle: '2026-10-28' },
      { user_id: bob.userId, type: 'barquette_perime', cle: '2026-10-28' },
    ])
    expect(envoyes.error).toBeNull()

    const { data, error } = await alice.client.rpc('export_my_data')
    expect(error).toBeNull()
    expect(data.rappel_reglages.map((r: any) => [r.user_id, r.type, r.actif]))
      .toEqual([[alice.userId, 'sortir_du_congelateur', true]])
    expect(data.rappels_envoyes.map((r: any) => [r.user_id, r.type, r.cle]))
      .toEqual([[alice.userId, 'sortir_du_congelateur', '2026-10-28']])

    /* Le journal des passages n'a rien de personnel : il n'est pas dans l'export. */
    expect(Object.keys(data)).not.toContain('rappel_passe')

    await a.from('rappel_envoye').delete().in('user_id', [alice.userId, bob.userId])
    await a.from('rappel_reglage').delete().in('user_id', [alice.userId, bob.userId])
  })

  it('exporte ses saisies de repas avec leurs lignes, et SEULEMENT les siennes (0230)', async () => {
    /* Une saisie est une donnée de santé de la personne : l'autre membre du foyer ne la reçoit pas. */
    const bob = await makeActor('bob-rgpd-saisies')
    const a = admin()
    expect((await a.from('user_profile').update({ household_id: alice.householdId }).eq('id', bob.userId)).error).toBeNull()
    const { data: slot } = await a.from('meal_slot').insert({
      household_id: alice.householdId, user_profile_id: alice.userId, day: '2026-11-20', meal: 'dejeuner',
    }).select().single()
    const { data: extra } = await a.from('meal_extra').insert({
      household_id: alice.householdId, meal_slot_id: slot!.id, label: 'yaourt', kcal: 70,
    }).select().single()
    const [sienne, autre] = [crypto.randomUUID(), crypto.randomUUID()]
    const pg = await connexion()
    try {
      await pg.query(
        `insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)
         values ($1, $3, $4, '2026-11-20', 'dejeuner', 'addition', true, $6),
                ($2, $3, $5, '2026-11-20', 'dejeuner', 'meal', true, $6)`,
        [sienne, autre, alice.householdId, alice.userId, bob.userId, '\\x' + 'ab'.repeat(32)])
      await pg.query('insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated) values ($1, $2, 0, true)',
        [sienne, extra!.id])

      const { data, error } = await alice.client.rpc('export_my_data')
      expect(error).toBeNull()
      expect(data.meal_entries).toEqual([expect.objectContaining({
        id: sienne, day: '2026-11-20', meal: 'dejeuner', kind: 'addition', version: 1, cancelled_at: null,
        lines: [{ extra_id: extra!.id, estimated: true, version: 1, amount: null, unit: null, unit_g: null,
          portion_id: null }],
      })])
    } finally {
      await pg.query('delete from public.meal_entry where id in ($1, $2)', [sienne, autre])
      await pg.end()
      await a.from('meal_slot').delete().eq('id', slot!.id)
    }
  })

  it('exporte ses habitudes avec leurs lignes, et SEULEMENT les siennes (0241)', async () => {
    /* Une habitude dit ce que la personne mange d'ordinaire : l'autre membre du foyer ne la reçoit pas. */
    const bob = await makeActor('bob-rgpd-habitudes')
    const a = admin()
    expect((await a.from('user_profile').update({ household_id: alice.householdId }).eq('id', bob.userId)).error).toBeNull()
    const [sienne, autre] = [crypto.randomUUID(), crypto.randomUUID()]
    const pg = await connexion()
    try {
      await pg.query(
        `insert into public.habit (id, household_id, person_id, name, times_used, last_used_at, created_at)
         values ($1, $3, $4, 'Mon dessert', 3, '2026-11-20T19:30:00Z', '2026-11-01T08:00:00Z'),
                ($2, $3, $5, 'Son goûter', 0, null, '2026-11-01T08:00:00Z')`,
        [sienne, autre, alice.householdId, alice.userId, bob.userId])
      await pg.query(
        `insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity)
         values ($1, 1, null, 'Granola', 'gram', 'g', 1, 40), ($1, 0, null, 'Fromage blanc', 'unit', 'pot', 100, 2),
                ($2, 0, null, 'Biscuit', 'unit', 'paquet', 30, 1)`,
        [sienne, autre])

      const { data, error } = await alice.client.rpc('export_my_data')
      expect(error).toBeNull()
      expect(data.habits).toEqual([{
        id: sienne, name: 'Mon dessert', times_used: 3, last_used_at: '2026-11-20T19:30:00+00:00',
        created_at: '2026-11-01T08:00:00+00:00',
        items: [
          { position: 0, food_id: null, name: 'Fromage blanc', mode: 'unit', unit_label: 'pot', unit_g: 100,
            usual_quantity: 2 },
          { position: 1, food_id: null, name: 'Granola', mode: 'gram', unit_label: 'g', unit_g: 1, usual_quantity: 40 },
        ],
      }])
    } finally {
      await pg.query('delete from public.habit where id in ($1, $2)', [sienne, autre])
      await pg.end()
    }
  })

  it('supprime le compte et ses données en cascade', async () => {
    const victim = await makeActor('victime')
    await victim.client.from('nutrition_target').insert({
      user_profile_id: victim.userId,
      kcal: 1, protein_g: 1, fiber_g: 1, carb_g: 1, fat_g: 1,
    })
    const { error } = await victim.client.rpc('delete_my_account')
    expect(error).toBeNull()

    const a = admin()
    const { data: prof } = await a.from('user_profile').select('id').eq('id', victim.userId)
    expect(prof, 'le profil doit avoir disparu').toHaveLength(0)
    const { data: tg } = await a.from('nutrition_target')
      .select('id').eq('user_profile_id', victim.userId)
    expect(tg, 'les cibles doivent avoir disparu en cascade').toHaveLength(0)
    const { data: u } = await a.auth.admin.getUserById(victim.userId)
    expect(u.user, "le compte d'authentification doit avoir disparu").toBeNull()
  })

  it('supprime le compte MÊME avec des charges communes', async () => {
    /* La fixture ci-dessus n'a aucune charge : un trigger posé sur la
       suppression de `charge_participant` a tué la suppression de compte
       pendant une journée entière sans la faire rougir. La cascade
       `user_profile → charge_participant` retire la ligne du partant de
       chaque charge commune ; c'est le cas NORMAL, pas un cas limite. */
    const victim = await makeActor('victime-commune')
    const { data: c } = await admin().from('charge').insert({
      household_id: victim.householdId, libelle: 'Loyer', montant_cents: 90_000,
      periodicite: 'mensuel', debut: '2026-01-01', commun: true,
    }).select().single()
    await admin().from('charge_participant').insert({
      charge_id: c!.id, user_profile_id: victim.userId,
      household_id: victim.householdId,
    })

    const { error } = await victim.client.rpc('delete_my_account')
    expect(error, `suppression refusée : ${error?.message}`).toBeNull()

    const { data: prof } = await admin().from('user_profile')
      .select('id').eq('id', victim.userId)
    expect(prof, 'le profil doit avoir disparu').toHaveLength(0)
  })
})

describe('supprimer son compte quand on a un compte en banque perso', () => {
  /*
   * Trouvé le 01/10/2026 en relisant la spec du Budget, vrai en prod : un
   * compte `perso` exige un titulaire (`compte_titulaire_coherent`, 0051), et
   * supprimer le profil met `titulaire_id` à null (`on delete set null`). Le
   * droit à l'effacement échouait donc pour tout membre qui avait déclaré son
   * compte — Kamil en a deux, dont un archivé. Aucun test n'en créait.
   */
  it('passe, seul au foyer, avec un compte actif et un archivé', async () => {
    const victim = await makeActor('victime-comptes')
    const { error: ce } = await admin().from('compte').insert([
      { household_id: victim.householdId, nom: 'Mon CA', genre: 'perso', titulaire_id: victim.userId },
      { household_id: victim.householdId, nom: 'Ancien CA', genre: 'perso', titulaire_id: victim.userId,
        archive_le: new Date().toISOString() },
    ])
    expect(ce, `l'amorce a échoué : ${ce?.message}`).toBeNull()

    const { error } = await victim.client.rpc('delete_my_account')
    expect(error, `suppression refusée : ${error?.message}`).toBeNull()
    const { data: u } = await admin().auth.admin.getUserById(victim.userId)
    expect(u.user, 'le compte d’authentification a survécu').toBeNull()
  })

  it('à deux, son compte part et les charges qui y étaient payées restent', async () => {
    const hote = await makeActor('hote-comptes')
    const a = admin()
    const email = `partante-${Date.now()}@test.local`
    const { data: cree } = await a.auth.admin.createUser(
      { email, password: 'test-password-12345', email_confirm: true })
    const partante = cree.user!.id
    await a.from('user_profile').insert({ id: partante, household_id: hote.householdId,
                                          display_name: 'Partante' })
    const client = createClient(process.env.VITE_SUPABASE_URL!,
      process.env.VITE_SUPABASE_ANON_KEY!, { auth: { persistSession: false } })
    await client.auth.signInWithPassword({ email, password: 'test-password-12345' })

    const { data: sien } = await a.from('compte').insert({ household_id: hote.householdId,
      nom: 'Son CA', genre: 'perso', titulaire_id: partante }).select().single()
    const { data: celuiDeLHote } = await a.from('compte').insert({ household_id: hote.householdId,
      nom: 'CA hôte', genre: 'perso', titulaire_id: hote.userId }).select().single()
    const { data: charge } = await a.from('charge').insert({
      household_id: hote.householdId, libelle: 'Forfait', montant_cents: 1_000,
      periodicite: 'mensuel', debut: '2026-01-01', compte_id: sien!.id,
    }).select().single()

    const { error } = await client.rpc('delete_my_account')
    expect(error, `suppression refusée : ${error?.message}`).toBeNull()

    const { data: reste } = await a.from('compte').select('id').eq('household_id', hote.householdId)
    expect(reste!.map(c => c.id), 'le compte de l’hôte est parti avec elle')
      .toEqual([celuiDeLHote!.id])
    const { data: c } = await a.from('charge').select('compte_id').eq('id', charge!.id).single()
    expect(c, 'la charge est partie avec son compte').not.toBeNull()
    expect(c!.compte_id).toBeNull()
  })
})
