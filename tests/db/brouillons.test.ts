/**
 * Ce que la migration 0262 doit tenir : le brouillon d'une recette lue est à la personne qui l'a lue, dans son foyer ;
 * aucun client ne l'écrit en direct ; deux fonctions l'ouvrent (le bail d'une lecture) et l'écrivent (une version) ;
 * il part sept jours après, avec le compte de la personne, et se purge chaque nuit.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

let sam: Actor
let lea: Actor
let neighbour: Actor
let owner: pg.Client
const TITLE_PREFIX = 'Banc 0262'
const MAX_CONTENT_BYTES = 204800

async function openDraft(actor: { client: Actor['client'] }, draft: string | null, kind: string | null) {
  const { data, error } = await actor.client.rpc('cuisiner_ouvre_un_brouillon', { p_draft: draft, p_source_kind: kind })
  expect(error).toBeNull()
  return data
}

async function writeDraft(
  actor: { client: Actor['client'] }, draft: string | null, version: number | null, state: string | null,
  content: unknown,
) {
  const { data, error } = await actor.client.rpc('cuisiner_ecrit_un_brouillon', {
    p_draft: draft, p_version: version, p_state: state, p_content: content,
  })
  expect(error).toBeNull()
  return data
}

async function draftRow(draft: string) {
  const { rows } = await owner.query(
    `select household_id, person_id, state, source_kind, content, version, kept_recipe_id, replaces_recipe_id,
            lease_until, created_at, expires_at,
            extract(epoch from lease_until - created_at)::int as lease_seconds,
            (expires_at - created_at)::text as lifetime,
            lease_until > now() + interval '80 seconds' as lease_renewed
       from public.recipe_draft where id = $1`, [draft])
  return rows[0] ?? null
}

/** Un brouillon de cette personne, déjà lu : ouvert puis écrit `ready` par les fonctions. */
async function readyDraft(actor: Actor, content: Record<string, unknown> = { title: 'Tarte' }) {
  const draft = crypto.randomUUID()
  expect(await openDraft(actor, draft, 'text')).toEqual({ status: 'ouvert', version: 1 })
  expect(await writeDraft(actor, draft, 1, 'ready', content)).toEqual({ status: 'ok', version: 2 })
  return draft
}

async function householdRecipe(actor: Actor) {
  const { data, error } = await actor.client.from('recipe').insert({
    title: `${TITLE_PREFIX} ${crypto.randomUUID()}`, origin: 'manuelle', owner_household_id: actor.householdId,
    yield_servings: 2,
  }).select().single()
  expect(error).toBeNull()
  return data!
}

const expireLease = (draft: string) =>
  owner.query(`update public.recipe_draft set lease_until = now() - interval '1 second' where id = $1`, [draft])
const expireDraft = (draft: string) =>
  owner.query(`update public.recipe_draft set expires_at = now() - interval '1 second' where id = $1`, [draft])

beforeAll(async () => {
  sam = await makeActor('sam-brouillons-0262')
  lea = await makeActor('lea-brouillons-0262')
  neighbour = await makeActor('voisin-brouillons-0262')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  owner = await connexion()
})

afterAll(async () => {
  const giveBack = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  giveBack('les recettes', (await admin().from('recipe').delete().like('title', `${TITLE_PREFIX} %`)).error)
  for (const actor of [sam, lea, neighbour])
    giveBack(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  giveBack('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('le brouillon est à la personne qui a lu', () => {
  it("Sam lit son brouillon ; Léa, du même foyer, et le voisin ne le lisent pas", async () => {
    const draft = await readyDraft(sam)
    const bySam = await sam.client.from('recipe_draft').select('id, content').eq('id', draft)
    expect(bySam.error).toBeNull()
    expect(bySam.data).toEqual([{ id: draft, content: { title: 'Tarte' } }])
    for (const other of [lea, neighbour]) {
      const read = await other.client.from('recipe_draft').select('id').eq('id', draft)
      expect(read.error).toBeNull()
      expect(read.data).toEqual([])
    }
  })

  it("partie dans un autre foyer, la personne ne lit, n'ouvre ni n'écrit plus le brouillon lu dans l'ancien", async () => {
    const nomad = await makeActor('nomade-brouillons-0262')
    try {
      const draft = await readyDraft(nomad)
      const { error } = await admin().from('user_profile').update({ household_id: neighbour.householdId })
        .eq('id', nomad.userId)
      expect(error).toBeNull()
      const read = await nomad.client.from('recipe_draft').select('id').eq('id', draft)
      expect(read.data).toEqual([])
      expect(await openDraft(nomad, draft, 'text')).toEqual({ status: 'identifiant_pris' })
      expect(await writeDraft(nomad, draft, 2, 'ready', { title: 'Autre' })).toEqual({ status: 'brouillon_introuvable' })
      expect((await draftRow(draft)).content).toEqual({ title: 'Tarte' })
    } finally {
      await admin().auth.admin.deleteUser(nomad.userId)
      await admin().from('household').delete().eq('id', nomad.householdId)
    }
  })

  it('aucun client ne l’insère, ne le modifie ni ne le supprime (42501)', async () => {
    const draft = await readyDraft(sam)
    const insertion = await sam.client.from('recipe_draft').insert({
      id: crypto.randomUUID(), household_id: sam.householdId, person_id: sam.userId, state: 'ready', source_kind: 'text',
    })
    expect(insertion.error?.code).toBe('42501')
    const update = await sam.client.from('recipe_draft').update({ content: {} }).eq('id', draft)
    expect(update.error?.code).toBe('42501')
    const removal = await sam.client.from('recipe_draft').delete().eq('id', draft)
    expect(removal.error?.code).toBe('42501')
    expect((await draftRow(draft)).content).toEqual({ title: 'Tarte' })
  })

  it('il part avec le compte de la personne', async () => {
    const leaving = await makeActor('partant-brouillons-0262')
    const draft = await readyDraft(leaving)
    const { error } = await admin().auth.admin.deleteUser(leaving.userId)
    expect(error).toBeNull()
    await admin().from('household').delete().eq('id', leaving.householdId)
    expect(await draftRow(draft)).toBeNull()
  })
})

describe('la table ne prend que ses valeurs', () => {
  const insert = (fields: Record<string, string>) => {
    const values: Record<string, string> = {
      id: `'${crypto.randomUUID()}'`, household_id: `'${sam.householdId}'`, person_id: `'${sam.userId}'`,
      state: `'ready'`, source_kind: `'text'`, ...fields,
    }
    return owner.query(
      `insert into public.recipe_draft (${Object.keys(values).join(', ')}) values (${Object.values(values).join(', ')})`)
  }

  it(`un contenu de ${MAX_CONTENT_BYTES} octets passe, un de plus est refusé (23514)`, async () => {
    // `{"t": "…"}` : 9 octets autour du texte.
    await insert({ content: `jsonb_build_object('t', repeat('a', ${MAX_CONTENT_BYTES - 9}))` })
    await expect(insert({ content: `jsonb_build_object('t', repeat('a', ${MAX_CONTENT_BYTES - 8}))` }))
      .rejects.toMatchObject({ code: '23514' })
  })

  it.each([
    ['un contenu qui n’est pas un objet', { content: `'[]'::jsonb` }],
    ['un état inconnu', { state: `'draft'` }],
    ['une source inconnue', { source_kind: `'fax'` }],
    ['une lecture sans bail', { state: `'reading'` }],
    ['un bail hors lecture', { lease_until: 'now()' }],
    ['une version nulle', { version: '0' }],
  ])('elle refuse %s (23514)', async (_case, fields) => {
    await expect(insert(fields)).rejects.toMatchObject({ code: '23514' })
  })

  it('une recette gardée ou corrigée qui disparaît laisse le brouillon (1241 : la correction survit)', async () => {
    const [kept, corrected] = [await householdRecipe(sam), await householdRecipe(sam)]
    const [keptDraft, correctionDraft] = [crypto.randomUUID(), crypto.randomUUID()]
    await insert({ id: `'${keptDraft}'`, state: `'kept'`, kept_recipe_id: `'${kept.id}'` })
    await insert({
      id: `'${correctionDraft}'`, source_kind: `'correction'`, replaces_recipe_id: `'${corrected.id}'`, replaces_version: '1',
    })
    expect((await sam.client.from('recipe').delete().in('id', [kept.id, corrected.id])).error).toBeNull()
    expect((await draftRow(keptDraft)).kept_recipe_id).toBeNull()
    expect(await draftRow(correctionDraft)).toMatchObject({ source_kind: 'correction', replaces_recipe_id: null })
  })
})

describe('ouvrir un brouillon : le bail d’une lecture', () => {
  it('un identifiant neuf ouvre une lecture de 90 s, pour sept jours, à la personne et à son foyer', async () => {
    const draft = crypto.randomUUID()
    expect(await openDraft(sam, draft, 'link')).toEqual({ status: 'ouvert', version: 1 })
    const row = await draftRow(draft)
    expect(row).toMatchObject({
      household_id: sam.householdId, person_id: sam.userId, state: 'reading', source_kind: 'link', version: 1,
      kept_recipe_id: null, replaces_recipe_id: null, lease_seconds: 90, lifetime: '7 days',
    })
    expect(row.content).toEqual({})
  })

  it('rouvert pendant son bail, il est en cours et ne change pas', async () => {
    const draft = crypto.randomUUID()
    await openDraft(sam, draft, 'text')
    const before = await draftRow(draft)
    expect(await openDraft(sam, draft, 'text')).toEqual({ status: 'en_cours' })
    expect(await draftRow(draft)).toEqual(before)
  })

  it('rouvert après son bail, la lecture reprend avec une nouvelle version et un nouveau bail', async () => {
    const draft = crypto.randomUUID()
    await openDraft(sam, draft, 'text')
    await expireLease(draft)
    expect(await openDraft(sam, draft, 'text')).toEqual({ status: 'ouvert', version: 2 })
    expect(await draftRow(draft)).toMatchObject({ state: 'reading', version: 2, lease_renewed: true })
  })

  it('rouvert après un échec, la lecture reprend et repart d’un contenu vide', async () => {
    const draft = crypto.randomUUID()
    await openDraft(sam, draft, 'dictation')
    expect(await writeDraft(sam, draft, 1, 'failed', { error: 'lecture_illisible' }))
      .toEqual({ status: 'ok', version: 2 })
    expect(await openDraft(sam, draft, 'dictation')).toEqual({ status: 'ouvert', version: 3 })
    const row = await draftRow(draft)
    expect(row).toMatchObject({ state: 'reading', version: 3, lease_renewed: true })
    expect(row.content).toEqual({})
  })

  it.each(['ready', 'kept'])('un brouillon %s est déjà lu : il ne change pas', async state => {
    const draft = await readyDraft(sam)
    await owner.query('update public.recipe_draft set state = $2 where id = $1', [draft, state])
    const before = await draftRow(draft)
    expect(await openDraft(sam, draft, 'text')).toEqual({ status: 'deja_lu', state, version: 2 })
    expect(await draftRow(draft)).toEqual(before)
  })

  it("une autre source sous le même identifiant, ou l'identifiant d'une autre personne : identifiant_pris", async () => {
    const draft = await readyDraft(sam)
    const before = await draftRow(draft)
    expect(await openDraft(sam, draft, 'photo')).toEqual({ status: 'identifiant_pris' })
    expect(await openDraft(lea, draft, 'text')).toEqual({ status: 'identifiant_pris' })
    expect(await openDraft(neighbour, draft, 'text')).toEqual({ status: 'identifiant_pris' })
    expect(await draftRow(draft)).toEqual(before)

    await expireDraft(draft)
    const expired = await draftRow(draft)
    expect(await openDraft(lea, draft, 'text'), "échu, il reste à Sam jusqu'à la purge")
      .toEqual({ status: 'identifiant_pris' })
    expect(await draftRow(draft)).toEqual(expired)
  })

  it('échu, il repart de zéro sous le même identifiant, quelle que soit sa source', async () => {
    const recipe = await householdRecipe(sam)
    const draft = await readyDraft(sam)
    await owner.query(
      `update public.recipe_draft set state = 'kept', kept_recipe_id = $2, expires_at = now() - interval '1 second',
              created_at = now() - interval '8 days' where id = $1`, [draft, recipe.id])
    expect(await openDraft(sam, draft, 'photo')).toEqual({ status: 'ouvert', version: 3 })
    const row = await draftRow(draft)
    expect(row).toMatchObject({
      state: 'reading', source_kind: 'photo', version: 3, kept_recipe_id: null, lease_seconds: 90, lifetime: '7 days',
      lease_renewed: true,
    })
    expect(row.content).toEqual({})
  })

  it.each([
    ['un identifiant absent', null, 'text'],
    ['une source absente', 'draft', null],
    ['une source inconnue', 'draft', 'fax'],
    ['une correction, qui ne s’ouvre pas ici', 'draft', 'correction'],
  ])('%s : parametre_invalide', async (_case, draft, kind) => {
    const id = draft === null ? null : crypto.randomUUID()
    expect(await openDraft(sam, id, kind)).toEqual({ status: 'parametre_invalide' })
    if (id) expect(await draftRow(id)).toBeNull()
  })

  it('deux ouvertures du même identifiant : la seconde attend la première, puis la trouve en cours', async () => {
    const draft = crypto.randomUUID()
    const [first, second] = [await connexion(), await connexion()]
    try {
      await commeLui(first, sam.userId)
      await commeLui(second, sam.userId)
      const opened = await first.query(`select public.cuisiner_ouvre_un_brouillon($1, 'text') as r`, [draft])
      expect(opened.rows[0].r).toEqual({ status: 'ouvert', version: 1 })
      const waiting = suivie(second.query(`select public.cuisiner_ouvre_un_brouillon($1, 'text') as r`, [draft]))
      await attends(300)
      expect(waiting.fini, 'la seconde doit attendre la première').toBe(false)
      await first.query('commit')
      const { rows } = await waiting.p
      await second.query('commit')
      expect(rows[0].r).toEqual({ status: 'en_cours' })
    } finally {
      await Promise.all([first.end(), second.end()])
    }
  })
})

describe('écrire un brouillon : une version', () => {
  it('la lecture finie écrit le contenu, rend la version suivante et lâche le bail', async () => {
    const draft = crypto.randomUUID()
    await openDraft(sam, draft, 'text')
    expect(await writeDraft(sam, draft, 1, 'ready', { title: 'Gratin', lines: [] })).toEqual({ status: 'ok', version: 2 })
    expect(await draftRow(draft)).toMatchObject({
      state: 'ready', content: { title: 'Gratin', lines: [] }, version: 2, lease_until: null,
    })
  })

  it('une correction réécrit un brouillon lu', async () => {
    const draft = await readyDraft(sam)
    expect(await writeDraft(sam, draft, 2, 'ready', { title: 'Tarte fine' })).toEqual({ status: 'ok', version: 3 })
    expect(await draftRow(draft)).toMatchObject({ state: 'ready', content: { title: 'Tarte fine' }, version: 3 })
  })

  it('une version périmée ne change rien et rend l’état et la version courants', async () => {
    const draft = await readyDraft(sam)
    expect(await writeDraft(sam, draft, 1, 'ready', { title: 'Autre' }))
      .toEqual({ status: 'version_perimee', state: 'ready', version: 2 })
    expect(await draftRow(draft)).toMatchObject({ content: { title: 'Tarte' }, version: 2 })
  })

  it('la lecture dont le bail a été repris ne peut plus écrire', async () => {
    const draft = crypto.randomUUID()
    await openDraft(sam, draft, 'text')
    await expireLease(draft)
    await openDraft(sam, draft, 'text')
    expect(await writeDraft(sam, draft, 1, 'ready', { title: 'Tard' }))
      .toEqual({ status: 'version_perimee', state: 'reading', version: 2 })
  })

  it.each([
    ['un échec qui deviendrait lu', 'failed', 'ready'],
    ['un brouillon lu qui deviendrait un échec', 'ready', 'failed'],
    ['un brouillon gardé', 'kept', 'ready'],
  ])('%s : transition_refusee, rien ne change', async (_case, from, to) => {
    const draft = await readyDraft(sam)
    await owner.query('update public.recipe_draft set state = $2 where id = $1', [draft, from])
    const before = await draftRow(draft)
    expect(await writeDraft(sam, draft, 2, to, { title: 'Autre' }))
      .toEqual({ status: 'transition_refusee', state: from, version: 2 })
    expect(await draftRow(draft)).toEqual(before)
  })

  it.each([
    ['un identifiant absent', null, 1, 'ready', {}],
    ['une version absente', 'draft', null, 'ready', {}],
    ['un état absent', 'draft', 1, null, {}],
    ['l’état gardé, réservé à « Garder »', 'draft', 1, 'kept', {}],
    ['l’état en lecture, réservé à l’ouverture', 'draft', 1, 'reading', {}],
    ['un contenu absent', 'draft', 1, 'ready', null],
    ['un contenu qui n’est pas un objet', 'draft', 1, 'ready', ['Tarte']],
  ])('%s : parametre_invalide', async (_case, draft, version, state, content) => {
    const id = draft === null ? null : crypto.randomUUID()
    if (id) await openDraft(sam, id, 'text')
    expect(await writeDraft(sam, id, version, state, content)).toEqual({ status: 'parametre_invalide' })
    if (id) expect(await draftRow(id)).toMatchObject({ state: 'reading', version: 1 })
  })

  it("un brouillon inconnu, échu, ou d'une autre personne : la même réponse, et rien ne change", async () => {
    const draft = await readyDraft(sam)
    const unknown = await writeDraft(sam, crypto.randomUUID(), 2, 'ready', {})
    expect(unknown).toEqual({ status: 'brouillon_introuvable' })
    expect(await writeDraft(lea, draft, 2, 'ready', { title: 'De Léa' })).toEqual(unknown)
    expect(await writeDraft(neighbour, draft, 2, 'ready', { title: 'Du voisin' })).toEqual(unknown)
    await expireDraft(draft)
    expect(await writeDraft(sam, draft, 2, 'ready', { title: 'Échu' })).toEqual(unknown)
    expect(await draftRow(draft)).toMatchObject({ content: { title: 'Tarte' }, version: 2 })
  })

  it('un contenu de plus de 200 Ko est refusé (23514)', async () => {
    const draft = await readyDraft(sam)
    const { error } = await sam.client.rpc('cuisiner_ecrit_un_brouillon', {
      p_draft: draft, p_version: 2, p_state: 'ready', p_content: { title: 'a'.repeat(MAX_CONTENT_BYTES) },
    })
    expect(error?.code).toBe('23514')
    expect(await draftRow(draft)).toMatchObject({ content: { title: 'Tarte' }, version: 2 })
  })

  it('deux écritures sur la même version : la seconde attend la première, puis apprend sa version périmée', async () => {
    const draft = await readyDraft(sam)
    const [first, second] = [await connexion(), await connexion()]
    try {
      await commeLui(first, sam.userId)
      await commeLui(second, sam.userId)
      const write = `select public.cuisiner_ecrit_un_brouillon($1, 2, 'ready', $2::jsonb) as r`
      await first.query(write, [draft, JSON.stringify({ title: 'Premier' })])
      const waiting = suivie(second.query(write, [draft, JSON.stringify({ title: 'Second' })]))
      await attends(300)
      expect(waiting.fini, 'la seconde doit attendre la première').toBe(false)
      await first.query('commit')
      const { rows } = await waiting.p
      await second.query('commit')
      expect(rows[0].r).toEqual({ status: 'version_perimee', state: 'ready', version: 3 })
    } finally {
      await Promise.all([first.end(), second.end()])
    }
    expect(await draftRow(draft)).toMatchObject({ content: { title: 'Premier' }, version: 3 })
  })
})

describe('sans foyer', () => {
  it('ouvrir et écrire rendent aucun_foyer', async () => {
    const orphan = await makeOrphan()
    try {
      const draft = crypto.randomUUID()
      expect(await openDraft(orphan, draft, 'text')).toEqual({ status: 'aucun_foyer' })
      expect(await writeDraft(orphan, draft, 1, 'ready', {})).toEqual({ status: 'aucun_foyer' })
      expect(await draftRow(draft)).toBeNull()
    } finally {
      await admin().auth.admin.deleteUser(orphan.userId)
    }
  })
})

describe('la purge', () => {
  it('efface tous les brouillons échus, au-delà d’un lot, et garde les autres', async () => {
    const living = await readyDraft(sam)
    const expired = await readyDraft(sam)
    await expireDraft(expired)
    await owner.query(
      `insert into public.recipe_draft (id, household_id, person_id, state, source_kind, expires_at)
       select gen_random_uuid(), $1, $2, 'failed', 'text', now() - interval '1 second' from generate_series(1, 1000)`,
      [lea.householdId, lea.userId])
    const { rows } = await owner.query('select private.cuisiner_purge_les_brouillons() as erased')
    expect(rows[0].erased).toBeGreaterThanOrEqual(1001)
    expect(await draftRow(expired)).toBeNull()
    expect(await draftRow(living)).not.toBeNull()
    const left = await owner.query('select count(*)::int as n from public.recipe_draft where expires_at <= now()')
    expect(left.rows[0].n).toBe(0)
  })

  it('un brouillon échu que la personne rouvre pendant la purge reste', async () => {
    const draft = await readyDraft(sam)
    await expireDraft(draft)
    const [reopening, purging] = [await connexion(), await connexion()]
    try {
      await commeLui(reopening, sam.userId)
      const opened = await reopening.query(`select public.cuisiner_ouvre_un_brouillon($1, 'text') as r`, [draft])
      expect(opened.rows[0].r).toEqual({ status: 'ouvert', version: 3 })
      const waiting = suivie(purging.query('select private.cuisiner_purge_les_brouillons()'))
      await attends(300)
      expect(waiting.fini, 'la purge doit attendre la réouverture').toBe(false)
      await reopening.query('commit')
      await waiting.p
    } finally {
      await Promise.all([reopening.end(), purging.end()])
    }
    expect(await draftRow(draft)).toMatchObject({ state: 'reading', version: 3 })
  })

  it('passe chaque nuit par pg_cron', async () => {
    const { rows } = await owner.query(
      `select schedule, command from cron.job where jobname = 'recipe-draft-purge'`)
    expect(rows).toEqual([{ schedule: '23 3 * * *', command: 'select private.cuisiner_purge_les_brouillons()' }])
  })
})

describe("l'export", () => {
  it('porte les brouillons de la personne, pas ceux de l’autre membre du foyer', async () => {
    const [ofSam, ofLea] = [await readyDraft(sam), await readyDraft(lea)]
    const { data, error } = await sam.client.rpc('export_my_data')
    expect(error).toBeNull()
    const ids = data.recipe_drafts.map((d: { id: string }) => d.id)
    expect(ids).toContain(ofSam)
    expect(ids).not.toContain(ofLea)
    expect(data.recipe_drafts.every((d: { person_id: string }) => d.person_id === sam.userId)).toBe(true)
  })
})
