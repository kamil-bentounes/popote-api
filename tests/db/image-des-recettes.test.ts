/**
 * L'image d'une recette (migration 0269, R13a) : `image_path` ne se pose que sous le dossier de son foyer,
 * sur une recette à lui ; le seau des images de sites est privé.
 */
import { createClient } from '@supabase/supabase-js'
import { beforeAll, describe, expect, it } from 'vitest'
import { admin, makeActor, type Actor } from './helpers/db'

const SITES = 'images-des-sites'
const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xdb, 0x00, 0x43, 0x00, 0xff, 0xd9])

let alice: Actor
let bob: Actor
beforeAll(async () => {
  alice = await makeActor('image-alice')
  bob = await makeActor('image-bob')
})

const recette = async (owner: string | null) => {
  const { data, error } = await admin().from('recipe').insert({
    title: 'Plat', origin: owner ? 'manuelle' : 'importee', owner_household_id: owner,
    source_url: owner ? null : `https://x/${Date.now()}-${Math.random()}`,
  }).select('id').single()
  expect(error).toBeNull()
  return data!.id as string
}
const pose = (a: Actor, id: string, path: string | null) =>
  a.client.from('recipe').update({ image_path: path }).eq('id', id).select('image_path')

describe('le chemin de l’image d’une recette', () => {
  it('un foyer pose et retire la photo de SA recette, sous SON dossier', async () => {
    const id = await recette(alice.householdId)
    const posee = await pose(alice, id, `${alice.householdId}/plat-1.jpg`)
    expect(posee.error).toBeNull()
    expect(posee.data).toEqual([{ image_path: `${alice.householdId}/plat-1.jpg` }])
    expect((await pose(alice, id, null)).error, 'retirer sa photo').toBeNull()
  })

  it('le chemin et l’adresse publique que l’ancienne appli charge s’écrivent ensemble', async () => {
    const id = await recette(alice.householdId)
    const path = `${alice.householdId}/plat-2.jpg`
    const image_url = alice.client.storage.from('photos-des-plats').getPublicUrl(path).data.publicUrl
    const posee = await alice.client.from('recipe').update({ image_path: path, image_url }).eq('id', id)
      .select('image_path, image_url')
    expect(posee.error).toBeNull()
    expect(posee.data).toEqual([{ image_path: path, image_url }])
  })

  it('refuse le dossier d’un autre foyer, celui du catalogue et tout nom qui n’est pas un fichier', async () => {
    const id = await recette(alice.householdId)
    for (const path of [
      `${bob.householdId}/plat.jpg`,
      'catalogue/plat.jpg',
      `${alice.householdId}/a/b.jpg`,
      `${alice.householdId}/..`,
      `${alice.householdId}/a..b.jpg`,
      `${alice.householdId}/.cache.jpg`,
      `${alice.householdId}/plat.jpg?x=1`,
    ]) {
      expect((await pose(alice, id, path)).error, `${path} est accepté`).not.toBeNull()
    }
  })

  it('ni la recette d’un autre foyer, ni celle du catalogue', async () => {
    const theirs = await recette(bob.householdId)
    const shared = await recette(null)
    await admin().from('recipe').update({ image_path: 'catalogue/site.jpg' }).eq('id', shared)

    expect((await pose(alice, theirs, `${alice.householdId}/p.jpg`)).data ?? [], 'chez Bob').toHaveLength(0)
    expect((await pose(alice, shared, `${alice.householdId}/p.jpg`)).error, 'posée sur le catalogue')
      .not.toBeNull()
    expect((await pose(alice, shared, null)).error, 'retirée du catalogue').not.toBeNull()
    const { data } = await admin().from('recipe').select('image_path').eq('id', shared).single()
    expect(data!.image_path).toBe('catalogue/site.jpg')
  })

  it('une recette créée par un foyer naît sans photo, ou avec la sienne', async () => {
    const sans = await alice.client.from('recipe')
      .insert({ title: 'Neuve', origin: 'manuelle', owner_household_id: alice.householdId }).select('id')
    expect(sans.error).toBeNull()
    const ailleurs = await alice.client.from('recipe').insert({
      title: 'Neuve', origin: 'manuelle', owner_household_id: alice.householdId,
      image_path: `${bob.householdId}/p.jpg`,
    })
    expect(ailleurs.error, 'née avec la photo d’un autre foyer').not.toBeNull()
  })
})

describe('le seau des images de sites', () => {
  it('existe, privé, borné en taille et en type', async () => {
    const { data, error } = await admin().storage.getBucket(SITES)
    expect(error).toBeNull()
    expect(data!.public).toBe(false)
    expect(data!.file_size_limit).toBe(2 * 1024 * 1024)
    expect(data!.allowed_mime_types).toEqual(['image/jpeg', 'image/png', 'image/webp'])
  })

  it('ni un compte ni un anonyme n’y lit ou n’y écrit ; le rôle de service, oui', async () => {
    const path = `catalogue/${Date.now()}-${Math.random().toString(36).slice(2)}.jpg`
    expect((await admin().storage.from(SITES).upload(path, JPEG, { contentType: 'image/jpeg' })).error)
      .toBeNull()
    const anonyme = createClient(process.env.VITE_SUPABASE_URL!, process.env.VITE_SUPABASE_ANON_KEY!,
      { auth: { persistSession: false } })
    for (const client of [alice.client, anonyme]) {
      expect((await client.storage.from(SITES).download(path)).error, 'lecture permise').not.toBeNull()
      const write = await client.storage.from(SITES)
        .upload(`catalogue/x-${Math.random()}.jpg`, JPEG, { contentType: 'image/jpeg' })
      expect(write.error, 'écriture permise').not.toBeNull()
    }
    const publicUrl = admin().storage.from(SITES).getPublicUrl(path).data.publicUrl
    expect((await fetch(publicUrl)).status, 'lue par son adresse publique').not.toBe(200)
  })
})
