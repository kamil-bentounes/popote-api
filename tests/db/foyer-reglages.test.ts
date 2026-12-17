/**
 * Le nom du foyer et la couleur de chacun (migration 0303, Foyer et réglages G5).
 *
 * Le nom : `household.custom_name` (forme `public.nom_de_foyer`), `name_version` tenue par un déclencheur, `name` qui
 * suit pour l'ancienne appli, `public.renomme_le_foyer`. La couleur : `user_profile.color_slot` (1 à 6, unique dans le
 * foyer), posée à l'arrivée, changée par `public.regle_la_couleur` seule, lue par `public.aujourdhui_etat` (P1).
 *
 * Les écritures du client passent par son client Supabase (rôle `authenticated`) ; les courses tiennent deux
 * transactions ouvertes. Chaque cas a son foyer (Sam et Léa). Ce fichier ne remet jamais la base à zéro.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

const db = admin()
let proprietaire: pg.Client
let seconde: pg.Client

beforeAll(async () => {
  proprietaire = await connexion()
  seconde = await connexion()
})
afterAll(async () => {
  await proprietaire.end()
  await seconde.end()
})

type Foyer = { sam: Actor; lea: Actor; householdId: string }

async function foyer(nom: string): Promise<Foyer> {
  const sam = await makeActor(`${nom}-sam`)
  const lea = await makeActor(`${nom}-lea`)
  expect((await db.from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)).error)
    .toBeNull()
  lea.householdId = sam.householdId
  return { sam, lea, householdId: sam.householdId }
}

type Nom = { name: string; custom_name: string | null; name_version: number }

async function nom(householdId: string): Promise<Nom> {
  const { data, error } = await db.from('household').select('name, custom_name, name_version')
    .eq('id', householdId).single()
  expect(error).toBeNull()
  return data as Nom
}

async function couleurs(householdId: string): Promise<Record<string, number | null>> {
  const { data, error } = await db.from('user_profile').select('id, color_slot').eq('household_id', householdId)
  expect(error).toBeNull()
  return Object.fromEntries(data!.map(p => [p.id, p.color_slot]))
}

type Renommage = { o_status: string; o_name: string | null; o_version: number | null }
type Couleur = { o_status: string; o_colors: { member_id: string; color_slot: number }[] | null }

async function renomme(membre: Actor, name: string | null, version: number): Promise<Renommage> {
  const { data, error } = await membre.client.rpc('renomme_le_foyer', { p_name: name, p_version: version })
  expect(error).toBeNull()
  return (data as Renommage[])[0]
}

async function regle(membre: { client: Actor['client'] }, memberId: string, color: number | null): Promise<Couleur> {
  const { data, error } = await membre.client.rpc('regle_la_couleur', { p_member: memberId, p_color: color })
  expect(error).toBeNull()
  return (data as Couleur[])[0]
}

const grille = (f: Foyer, sam: number, lea: number) => [
  { member_id: f.sam.userId, color_slot: sam },
  { member_id: f.lea.userId, color_slot: lea },
].sort((a, b) => a.member_id.localeCompare(b.member_id))

describe('le nom du foyer : sa forme', () => {
  it.each([
    ['un caractère', 'a'],
    ['quarante caractères', 'é'.repeat(40)],
    ['du balisage, rendu tel quel', '<b>x</b>'],
  ])('accepte %s', async (_cas, valeur) => {
    const { sam, householdId } = await foyer('nom-accepte')
    expect((await sam.client.from('household').update({ custom_name: valeur }).eq('id', householdId)).error)
      .toBeNull()
    expect((await nom(householdId)).custom_name).toBe(valeur)
  })

  it.each([
    ['vide', ''],
    ['de quarante et un caractères', 'é'.repeat(41)],
    ['entouré d’espaces', ' Chez nous'],
    ['avec un saut de ligne', 'Chez\nnous'],
    ['avec un renversement bidi (U+202E)', 'Chez\u202Enous'],
    ['avec une jointure invisible (U+2060)', 'Chez\u2060nous'],
    ['avec un trait d’union conditionnel (U+00AD)', 'Chez\u00ADnous'],
    ['avec une espace de largeur nulle (U+200B)', 'Chez\u200Bnous'],
    ['avec un lien http', 'http://x.fr'],
    ['avec un lien www', 'www.x.fr'],
    ['avec un schéma quelconque', 'x://y'],
  ])('refuse un nom %s (check_violation)', async (_cas, valeur) => {
    const { sam, householdId } = await foyer('nom-refuse')
    const { error } = await sam.client.from('household').update({ custom_name: valeur }).eq('id', householdId)
    expect(error?.code).toBe('23514')
    expect((await nom(householdId)).custom_name).toBeNull()
  })
})

describe('le nom du foyer : sa version et le nom de l’ancienne appli', () => {
  it('augmente la version à chaque changement du nom, et à lui seul', async () => {
    const { sam, householdId } = await foyer('version')
    const depart = (await nom(householdId)).name_version

    await sam.client.from('household').update({ custom_name: 'Les Popotes' }).eq('id', householdId)
    expect((await nom(householdId)).name_version).toBe(depart + 1)
    await sam.client.from('household').update({ custom_name: 'Les Popotes' }).eq('id', householdId)
    expect((await nom(householdId)).name_version).toBe(depart + 1)
    await sam.client.from('household').update({ food_budget_eur: 400 }).eq('id', householdId)
    expect((await nom(householdId)).name_version).toBe(depart + 1)
    await sam.client.from('household').update({ custom_name: 'Chez nous' }).eq('id', householdId)
    expect((await nom(householdId)).name_version).toBe(depart + 2)
  })

  it('ignore une version écrite à la main par un client', async () => {
    const { sam, householdId } = await foyer('version-a-la-main')
    const depart = (await nom(householdId)).name_version

    expect((await sam.client.from('household').update({ name_version: 99 }).eq('id', householdId)).error).toBeNull()
    expect((await nom(householdId)).name_version).toBe(depart)
    await sam.client.from('household').update({ custom_name: 'Les Popotes', name_version: 99 }).eq('id', householdId)
    expect((await nom(householdId)).name_version).toBe(depart + 1)
  })

  it('fait suivre `name`, que lit l’ancienne appli ; effacer le nom l’oublie (0932)', async () => {
    const { sam, householdId } = await foyer('suit')
    await sam.client.from('household').update({ custom_name: 'Les Popotes' }).eq('id', householdId)
    const pose = await nom(householdId)
    expect(pose).toMatchObject({ name: 'Les Popotes', custom_name: 'Les Popotes' })

    await sam.client.from('household').update({ custom_name: null }).eq('id', householdId)
    expect(await nom(householdId)).toEqual({
      name: 'Mon foyer', custom_name: null, name_version: pose.name_version + 1,
    })
  })

  it('oublie les noms déjà effacés et reporte ceux de l’ancienne appli, et eux seuls (le rattrapage de 0932)', async () => {
    const migration = readFileSync('supabase/migrations/0932_effacer_le_nom_du_foyer_l_oublie.sql', 'utf8')
    const rattrapage = migration.match(/alter table public\.household disable trigger[\s\S]*?enable trigger \w+;/)![0]
    const efface = await foyer('rattrapage-efface')
    const ancienneAppli = await foyer('rattrapage-ancienne-appli')
    const parDefaut = await foyer('rattrapage-par-defaut')
    const horsForme = await foyer('rattrapage-hors-forme')
    const horsFormeJamaisNomme = await foyer('rattrapage-hors-forme-jamais-nomme')
    const nomme = await foyer('rattrapage-nomme')

    await proprietaire.query('begin')
    try {
      await proprietaire.query('alter table public.household disable trigger household_version')
      const pose = 'update public.household set name = $2, custom_name = $3, name_version = $4 where id = $1'
      await proprietaire.query(pose, [efface.householdId, 'Les Popotes', null, 3])
      await proprietaire.query(pose, [ancienneAppli.householdId, '  Chez nous ', null, 1])
      await proprietaire.query(pose, [parDefaut.householdId, 'Mon foyer', null, 1])
      await proprietaire.query(pose, [horsForme.householdId, 'Voir www.x.fr', null, 3])
      await proprietaire.query(pose, [horsFormeJamaisNomme.householdId, 'Voir www.x.fr', null, 1])
      await proprietaire.query(pose, [nomme.householdId, 'Les Popotes', 'Les Popotes', 2])
      await proprietaire.query('alter table public.household enable trigger household_version')

      const lis = async () => {
        const { rows } = await proprietaire.query(
          'select id, name, custom_name, name_version from public.household where id = any($1)',
          [[efface, ancienneAppli, parDefaut, horsForme, horsFormeJamaisNomme, nomme].map(f => f.householdId)])
        return Object.fromEntries(rows.map(r => [r.id, [r.name, r.custom_name, r.name_version]]))
      }
      const attendu = {
        [efface.householdId]: ['Mon foyer', null, 3],
        [ancienneAppli.householdId]: ['Chez nous', 'Chez nous', 2],
        [parDefaut.householdId]: ['Mon foyer', null, 1],
        [horsForme.householdId]: ['Voir www.x.fr', null, 3],
        [horsFormeJamaisNomme.householdId]: ['Voir www.x.fr', null, 1],
        [nomme.householdId]: ['Les Popotes', 'Les Popotes', 2],
      }

      await proprietaire.query(rattrapage)
      expect(await lis()).toEqual(attendu)

      await proprietaire.query(rattrapage)
      expect(await lis()).toEqual(attendu)
    } finally {
      await proprietaire.query('rollback')
    }
  })

  it('recopie dans `custom_name` un `name` valide écrit par l’ancienne appli', async () => {
    const { sam, householdId } = await foyer('ancienne-appli')
    const depart = (await nom(householdId)).name_version

    await sam.client.from('household').update({ name: '  Chez nous  ' }).eq('id', householdId)
    expect(await nom(householdId)).toEqual({ name: 'Chez nous', custom_name: 'Chez nous', name_version: depart + 1 })
  })

  it('efface `custom_name` quand l’ancienne appli écrit un `name` hors de la forme, et garde ce `name`', async () => {
    const { sam, householdId } = await foyer('ancienne-appli-hors-forme')
    await sam.client.from('household').update({ custom_name: 'Les Popotes' }).eq('id', householdId)
    const pose = await nom(householdId)

    await sam.client.from('household').update({ name: 'Voir www.x.fr' }).eq('id', householdId)
    expect(await nom(householdId)).toEqual({
      name: 'Voir www.x.fr', custom_name: null, name_version: pose.name_version + 1,
    })
  })
})

describe('renomme_le_foyer', () => {
  it('renomme et rend la version neuve ; un second renommage avec la même version est périmé', async () => {
    const { sam, lea, householdId } = await foyer('renomme')
    const depart = (await nom(householdId)).name_version

    expect(await renomme(sam, 'Les Popotes', depart))
      .toEqual({ o_status: 'ok', o_name: 'Les Popotes', o_version: depart + 1 })
    expect(await renomme(lea, 'Chez nous', depart))
      .toEqual({ o_status: 'version_perimee', o_name: 'Les Popotes', o_version: depart + 1 })
    expect(await nom(householdId)).toMatchObject({ custom_name: 'Les Popotes', name_version: depart + 1 })
  })

  it('efface le nom avec `null`', async () => {
    const { sam, householdId } = await foyer('renomme-efface')
    const { o_version } = await renomme(sam, 'Les Popotes', (await nom(householdId)).name_version)

    expect(await renomme(sam, null, o_version!))
      .toEqual({ o_status: 'ok', o_name: null, o_version: o_version! + 1 })
  })

  it.each([[''], ['Chez\nnous'], ['www.x.fr']])('refuse %j sans rien écrire', async valeur => {
    const { sam, householdId } = await foyer('renomme-invalide')
    const avant = await nom(householdId)

    expect(await renomme(sam, valeur, avant.name_version))
      .toEqual({ o_status: 'nom_invalide', o_name: null, o_version: null })
    expect(await nom(householdId)).toEqual(avant)
  })

  it('rend `aucun_foyer` à une personne sans profil', async () => {
    const orphelin = await makeOrphan()
    const { data, error } = await orphelin.client.rpc('renomme_le_foyer', { p_name: 'x', p_version: 1 })
    expect(error).toBeNull()
    expect(data).toEqual([{ o_status: 'aucun_foyer', o_name: null, o_version: null }])
  })
})

describe('la couleur de chacun : à l’arrivée', () => {
  it('donne le premier numéro libre à un profil inséré, quoi qu’il ait écrit', async () => {
    const sam = await makeActor('arrivee-sam')
    expect(await couleurs(sam.householdId)).toEqual({ [sam.userId]: 1 })
    await proprietaire.query('update public.user_profile set color_slot = 2 where id = $1', [sam.userId])

    const lea = await makeOrphan()
    const { error } = await db.from('user_profile')
      .insert({ id: lea.userId, household_id: sam.householdId, display_name: 'arrivee-lea', color_slot: 2 })
    expect(error).toBeNull()
    expect(await couleurs(sam.householdId)).toEqual({ [sam.userId]: 2, [lea.userId]: 1 })
  })

  it('donne le premier numéro libre de son nouveau foyer à un profil déplacé', async () => {
    const { sam, lea, householdId } = await foyer('deplace')
    expect(await couleurs(householdId)).toEqual({ [sam.userId]: 1, [lea.userId]: 2 })
  })

  it('remplit les profils existants par ancienneté (le remplissage de la migration)', async () => {
    const migration = readFileSync('supabase/migrations/0303_nom_et_couleur_du_foyer.sql', 'utf8')
    const remplissage = migration.match(/update public\.user_profile p\s+set color_slot[^;]*;/)![0]
    const { sam, lea, householdId } = await foyer('remplissage')

    await proprietaire.query('begin')
    try {
      await proprietaire.query(
        `update public.user_profile set color_slot = null, created_at = created_at - interval '1 day' where id = $1`,
        [lea.userId])
      await proprietaire.query('update public.user_profile set color_slot = null where id = $1', [sam.userId])
      await proprietaire.query(remplissage)
      const { rows } = await proprietaire.query(
        'select id, color_slot from public.user_profile where household_id = $1', [householdId])
      expect(Object.fromEntries(rows.map(r => [r.id, r.color_slot]))).toEqual({ [lea.userId]: 1, [sam.userId]: 2 })
    } finally {
      await proprietaire.query('rollback')
    }
  })

  it('libère la couleur de celui qui part', async () => {
    const { sam, lea } = await foyer('depart')
    expect((await db.from('user_profile').delete().eq('id', lea.userId)).error).toBeNull()
    expect((await regle(sam, sam.userId, 2)).o_status).toBe('ok')
  })

  it('n’a jamais deux fois la même couleur dans un foyer (index unique)', async () => {
    const { sam, lea } = await foyer('unique')
    await expect(proprietaire.query('update public.user_profile set color_slot = 1 where id = $1', [lea.userId]))
      .rejects.toMatchObject({ code: '23505' })
    await expect(proprietaire.query('update public.user_profile set color_slot = 2 where id = $1', [sam.userId]))
      .rejects.toMatchObject({ code: '23505' })
  })
})

describe('regle_la_couleur', () => {
  it('pose une couleur libre et rend la grille', async () => {
    const f = await foyer('regle-libre')
    expect(await regle(f.sam, f.sam.userId, 4)).toEqual({ o_status: 'ok', o_colors: grille(f, 4, 2) })
    expect(await couleurs(f.householdId)).toEqual({ [f.sam.userId]: 4, [f.lea.userId]: 2 })
  })

  it('refuse une couleur prise et rend la grille ; pas d’échange direct', async () => {
    const f = await foyer('regle-prise')
    expect(await regle(f.sam, f.sam.userId, 2)).toEqual({ o_status: 'couleur_prise', o_colors: grille(f, 1, 2) })
    expect(await regle(f.sam, f.lea.userId, 1)).toEqual({ o_status: 'couleur_prise', o_colors: grille(f, 1, 2) })
  })

  it('rend `already_done` pour sa propre couleur', async () => {
    const f = await foyer('regle-deja')
    expect(await regle(f.lea, f.lea.userId, 2)).toEqual({ o_status: 'already_done', o_colors: grille(f, 1, 2) })
  })

  it('laisse chacun changer la couleur de l’autre', async () => {
    const f = await foyer('regle-autre')
    expect((await regle(f.lea, f.sam.userId, 6)).o_status).toBe('ok')
    expect((await regle(f.sam, f.lea.userId, 5)).o_status).toBe('ok')
    expect(await couleurs(f.householdId)).toEqual({ [f.sam.userId]: 6, [f.lea.userId]: 5 })
  })

  it('rend `membre_introuvable` pour le membre d’un autre foyer, sans rien écrire', async () => {
    const f = await foyer('regle-etranger')
    const etranger = await makeActor('regle-etranger-autre')
    expect(await regle(f.sam, etranger.userId, 3)).toEqual({ o_status: 'membre_introuvable', o_colors: null })
    expect(await couleurs(etranger.householdId)).toEqual({ [etranger.userId]: 1 })
  })

  it.each([[null], [0], [7]])('rend `couleur_invalide` pour %j, sans rien écrire', async couleur => {
    const f = await foyer('regle-invalide')
    expect(await regle(f.sam, f.sam.userId, couleur)).toEqual({ o_status: 'couleur_invalide', o_colors: null })
    expect(await couleurs(f.householdId)).toEqual({ [f.sam.userId]: 1, [f.lea.userId]: 2 })
  })

  it('rend `aucun_foyer` à une personne sans profil', async () => {
    const f = await foyer('regle-orphelin')
    const orphelin = await makeOrphan()
    expect(await regle(orphelin, f.sam.userId, 3)).toEqual({ o_status: 'aucun_foyer', o_colors: null })
  })

  it('refuse à `authenticated` d’écrire `color_slot` directement (42501), pas le reste de son profil', async () => {
    const f = await foyer('garde')
    const direct = await f.sam.client.from('user_profile').update({ color_slot: 4 }).eq('id', f.sam.userId)
    expect(direct.error?.code).toBe('42501')
    expect(await couleurs(f.householdId)).toEqual({ [f.sam.userId]: 1, [f.lea.userId]: 2 })

    const prenom = await f.sam.client.from('user_profile').update({ display_name: 'garde-sam-bis' })
      .eq('id', f.sam.userId)
    expect(prenom.error).toBeNull()
  })

  it('départage deux poses de la même couleur : l’une `ok`, l’autre `couleur_prise`, sans erreur', async () => {
    const f = await foyer('course')
    await commeLui(proprietaire, f.sam.userId)
    await commeLui(seconde, f.lea.userId)
    try {
      const premiere = await proprietaire.query('select * from public.regle_la_couleur($1, 3)', [f.sam.userId])
      expect(premiere.rows[0].o_status).toBe('ok')
      const deuxieme = suivie(seconde.query('select * from public.regle_la_couleur($1, 3)', [f.lea.userId]))
      await attends(300)
      expect(deuxieme.fini).toBe(false)
      await proprietaire.query('commit')
      expect((await deuxieme.p).rows[0]).toEqual({ o_status: 'couleur_prise', o_colors: grille(f, 3, 2) })
    } finally {
      await proprietaire.query('rollback')
      await seconde.query('rollback')
    }
  })

  it('prend le verrou du foyer avant les lignes', async () => {
    const f = await foyer('verrou')
    await proprietaire.query('begin')
    await commeLui(seconde, f.sam.userId)
    try {
      await proprietaire.query('select public.verrou_du_foyer($1)', [f.householdId])
      const pid = (await seconde.query('select pg_backend_pid() as pid')).rows[0].pid
      const pose = suivie(seconde.query('select * from public.regle_la_couleur($1, 3)', [f.sam.userId]))
      await attends(300)
      expect(pose.fini).toBe(false)
      const attente = await proprietaire.query(
        'select wait_event_type, wait_event from pg_stat_activity where pid = $1', [pid])
      expect(attente.rows[0]).toEqual({ wait_event_type: 'Lock', wait_event: 'advisory' })
      await proprietaire.query('commit')
      expect((await pose.p).rows[0].o_status).toBe('ok')
    } finally {
      await proprietaire.query('rollback')
      await seconde.query('rollback')
    }
  })
})

describe('la couleur dans « Aujourd’hui » (P1)', () => {
  it('rend la couleur choisie, et un changement fait par l’autre', async () => {
    const f = await foyer('p1')
    expect((await regle(f.lea, f.sam.userId, 5)).o_status).toBe('ok')
    const { data, error } = await f.sam.client.rpc('aujourdhui_etat', { p_day: '2027-03-10', p_meal: 'diner' })
    expect(error).toBeNull()
    expect(data.person).toEqual({ first_name: 'p1-sam', color_slot: 5 })
  })
})

describe('les sorties', () => {
  it.each(['public.renomme_le_foyer(text, integer)', 'public.regle_la_couleur(uuid, integer, integer)'])(
    '%s préfixe ses sorties par `o_`', async signature => {
      const { rows } = await proprietaire.query(
        `select array_agg(a.n) as sorties
           from pg_proc p, unnest(p.proargnames, p.proargmodes) as a(n, m)
          where p.oid = $1::regprocedure and a.m = 't'`, [signature])
      expect(rows[0].sorties.length).toBeGreaterThan(0)
      expect(rows[0].sorties.filter((n: string) => !n.startsWith('o_'))).toEqual([])
    })
})
