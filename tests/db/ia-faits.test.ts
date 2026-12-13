/**
 * La mémoire longue de l'assistant (migration 0324) : un fait est une catégorie fermée et un objet du référentiel,
 * écrit depuis la charge d'un bloc `fait` par une fonction qu'aucun rôle d'API n'exécute ; la personne lit ses faits
 * et ceux du foyer, jamais ceux de l'autre membre ; 60 faits par portée ; revue à 12 mois.
 *
 * Chaque scénario joue dans une transaction annulée, à des instants de 2030 : la pile locale sert à d'autres bancs.
 * Seul le scénario à deux sessions valide ses lignes, retirées avec le foyer à la fin.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { attends, connexion, suivie, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []
const alimentsCrees: string[] = []

const ROLES = ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']
const COLONNES = ['id', 'household_id', 'person_id', 'portee', 'categorie', 'food_id', 'valeur', 'version',
  'revoir_le', 'cree_le', 'modifie_le']
const OUVERTES_A_L_API = [
  'private.ia_corrige_un_fait(uuid, uuid, uuid, integer, jsonb, text)',
  'private.ia_supprime_un_fait(uuid, uuid, uuid)',
]
const FERMEES = [
  'private.ia_enregistre_le_fait(uuid, uuid, uuid)',
  'private.ia_fait_admis(text, uuid, text)',
  'private.ia_fait_plafond()',
  'private.ia_tient_le_membre(uuid, uuid)',
  'private.ia_objet_du_fait(text, jsonb)',
  'private.ia_purge_les_faits()',
]
const T = '2030-03-04T10:00:00Z'
const JOUR = 24 * 60 * 60_000

const plus = (ms: number, depuis = T): string => new Date(Date.parse(depuis) + ms).toISOString()

type Fait = {
  id: string, household_id: string, person_id: string | null, portee: string, categorie: string,
  food_id: string | null, valeur: string | null, version: number, revoir_le: string, cree_le: string, modifie_le: string
}
type Charge = Record<string, unknown>

async function foyer(): Promise<string> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `faits-${id.slice(0, 8)}`])
  foyers.push(id)
  return id
}

async function personne(foyerId: string): Promise<string> {
  const id = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `faits-${id.slice(0, 6)}`])
  return id
}

async function aliments(noms: string[]): Promise<string[]> {
  const ids: string[] = []
  for (const nom of noms) ids.push(await aliment(nom))
  return ids
}

async function aliment(nom: string): Promise<string> {
  const id = randomUUID()
  await admin.query(`insert into public.food (id, source, source_code, name) values ($1, 'ciqual', $2, $3)`,
    [id, `faits-${id}`, nom])
  alimentsCrees.push(id)
  return id
}

/** Ce que fait un rôle à un instant donné, dans la transaction du scénario ; `null` : le propriétaire des fonctions. */
type Acteur = (instant: string, requete: string, parametres?: unknown[]) => Promise<pg.QueryResult>
const comme = (client: pg.Client, role: string | null): Acteur => async (instant, requete, parametres = []) => {
  await client.query(`select set_config('popote.maintenant', $1, true)`, [instant])
  if (role) await client.query(`set local role ${role}`)
  const resultat = await client.query(requete, parametres)
  await client.query('reset role')
  return resultat
}
const api = (client = admin) => comme(client, 'popote_api')
const proprietaire = (client = admin) => comme(client, null)

async function scenario(corps: () => Promise<void>): Promise<void> {
  await admin.query('begin')
  try {
    await corps()
  } finally {
    await admin.query('rollback')
  }
}

/** Ce que lit un membre connecté (`authenticated`, `auth.uid()` = lui), dans la transaction du scénario. */
async function commeMembre(membre: string, requete: string, parametres: unknown[] = []): Promise<pg.QueryResult> {
  await admin.query(`select set_config('popote.maintenant', $1, true)`, [T])
  await admin.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: membre, role: 'authenticated' })])
  await admin.query('set local role authenticated')
  const resultat = await admin.query(requete, parametres)
  await admin.query('reset role')
  return resultat
}

/** L'erreur que lève `essai`, la transaction du scénario rendue utilisable ensuite. */
async function refus(essai: () => Promise<unknown>): Promise<{ code: string, message: string }> {
  await admin.query('savepoint refus')
  try {
    await essai()
  } catch (erreur) {
    await admin.query('rollback to savepoint refus')
    return erreur as { code: string, message: string }
  }
  throw new Error('aucun refus')
}

/** Un bloc en attente (`fait`, sauf dit autrement), proposé à la personne dans un fil à elle. */
async function blocDeFait(f: string, p: string, charge: Charge,
  { instant = T, client = admin, genre = 'fait' } = {}): Promise<string> {
  const appel = api(client)
  const fil = (await appel(instant, 'select private.ia_cree_le_fil($1, $2) as id', [f, p])).rows[0].id
  const tour = randomUUID()
  const { jeton } = (await appel(instant, 'select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
    [f, p, fil, tour, randomUUID().replaceAll('-', '').repeat(2), 'Retiens-le'])).rows[0]
  const { bloc } = (await appel(instant, 'select private.ia_cree_le_bloc($1, $2, $3, $4, $5, $6, true) as bloc',
    [f, p, fil, jeton, genre, JSON.stringify(charge)])).rows[0]
  return bloc.id
}

const enregistre = async (p: string, f: string, bloc: string, instant = T, client = admin): Promise<Fait> =>
  (await proprietaire(client)(instant, 'select private.ia_enregistre_le_fait($1, $2, $3) as fait', [p, f, bloc]))
    .rows[0].fait

/** Le fait validé depuis un bloc proposé à cette personne. */
const valide = async (f: string, p: string, charge: Charge, instant = T, client = admin): Promise<Fait> =>
  enregistre(p, f, await blocDeFait(f, p, charge, { instant, client }), instant, client)

const corrige = async (f: string, p: string, fait: string, version: number | null, objet: Charge, portee: string,
  instant = T, client = admin): Promise<{ issue: string, fait: Fait | null }> =>
  (await api(client)(instant, 'select * from private.ia_corrige_un_fait($1, $2, $3, $4, $5, $6)',
    [f, p, fait, version, JSON.stringify(objet), portee])).rows[0]

const supprime = async (f: string, p: string, fait: string): Promise<boolean> =>
  (await api()(T, 'select private.ia_supprime_un_fait($1, $2, $3) as ok', [f, p, fait])).rows[0].ok

const faitsDe = async (f: string): Promise<Fait[]> =>
  (await admin.query('select * from public.ia_fait where household_id = $1 order by id', [f])).rows
const idsDe = async (f: string): Promise<string[]> => (await faitsDe(f)).map(fait => fait.id)

const aime = (food: string, portee = 'moi'): Charge => ({ categorie: 'aime', portee, objet: { food_id: food } })
const naimePas = (food: string, portee = 'moi'): Charge =>
  ({ categorie: 'n_aime_pas', portee, objet: { food_id: food }, garde_sante: false })

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.query('delete from public.food where id = any($1)', [alimentsCrees])
  await admin.end()
})

describe('les droits', () => {
  it('`ia_fait` : RLS forcée, `select` de ses colonnes pour la personne, rien d’autre ni aux autres', async () => {
    const { rows } = await admin.query(
      `select relrowsecurity and relforcerowsecurity as forcee from pg_class where oid = 'public.ia_fait'::regclass`)
    expect(rows[0].forcee).toBe(true)
    for (const role of ROLES) {
      for (const privilege of ['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']) {
        const { rows: droit } = await admin.query(`select has_table_privilege($1, 'public.ia_fait', $2) as ok`,
          [role, privilege])
        expect([role, privilege, droit[0].ok]).toEqual([role, privilege, false])
      }
      for (const privilege of ['select', 'insert', 'update', 'references']) {
        for (const colonne of COLONNES) {
          const { rows: droit } = await admin.query(
            `select has_column_privilege($1, 'public.ia_fait', $2, $3) as ok`, [role, colonne, privilege])
          const attendu = role === 'authenticated' && privilege === 'select'
          expect([role, colonne, privilege, droit[0].ok]).toEqual([role, colonne, privilege, attendu])
        }
      }
    }
    const { rows: politiques } = await admin.query(
      `select polroles::regrole[]::text[] as roles, polcmd from pg_policy where polrelid = 'public.ia_fait'::regclass`)
    expect(politiques).toEqual([{ roles: ['authenticated'], polcmd: 'r' }])
  })

  it('aucun rôle d’API n’exécute `ia_enregistre_le_fait` ; `popote_api` seul corrige et supprime', async () => {
    for (const fonction of [...OUVERTES_A_L_API, ...FERMEES]) {
      for (const role of ROLES) {
        const { rows } = await admin.query(`select has_function_privilege($1, $2, 'execute') as ok`, [role, fonction])
        const attendu = role === 'popote_api' && OUVERTES_A_L_API.includes(fonction)
        expect([fonction, role, rows[0].ok]).toEqual([fonction, role, attendu])
      }
    }
  })
})

describe('l’écriture d’un fait depuis un bloc', () => {
  it('écrit le fait de la personne, ou celui du foyer, revu à 12 mois ; le revalider rend le même', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const champignon = await aliment('Champignon de Paris')
      const bloc = await blocDeFait(f, sam, naimePas(champignon))

      const fait = await enregistre(sam, f, bloc)
      expect(fait).toMatchObject({ household_id: f, person_id: sam, portee: 'moi', categorie: 'n_aime_pas',
        food_id: champignon, valeur: null, version: 1 })
      expect(new Date(fait.revoir_le).toISOString()).toBe('2031-03-04T10:00:00.000Z')
      expect((await enregistre(sam, f, bloc, plus(JOUR))).id).toBe(fait.id)
      expect((await valide(f, sam, naimePas(champignon))).id).toBe(fait.id)

      const four = await valide(f, sam, { categorie: 'materiel', portee: 'foyer', objet: { valeur: 'four' } })
      expect(four).toMatchObject({ person_id: null, portee: 'foyer', categorie: 'materiel', food_id: null,
        valeur: 'four' })
      expect(await faitsDe(f)).toHaveLength(2)
    })
  })

  it('refuse une catégorie ou un objet hors du référentiel, une catégorie de santé, et n’écrit rien', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const autre = await personne(await foyer())
      const champignon = await aliment('Champignon de Paris')
      const charges: Charge[] = [
        { categorie: 'allergie', portee: 'moi', objet: { food_id: champignon } },
        { categorie: 'regime', portee: 'moi', objet: { valeur: 'halal' } },
        { categorie: 'traitement', portee: 'moi', objet: { valeur: 'insuline le matin' } },
        { categorie: 'aime', portee: 'moi', objet: { food_id: randomUUID() } },
        { categorie: 'aime', portee: 'moi', objet: { food_id: 'champignons' } },
        { categorie: 'aime', portee: 'moi', objet: { valeur: 'champignons' } },
        { categorie: 'aime', portee: 'moi', objet: { food_id: champignon, valeur: 'four' } },
        { categorie: 'aime', portee: 'moi', objet: { food_id: champignon, libelle: 'les champignons de Léa' } },
        { categorie: 'aime', portee: 'moi', objet: champignon },
        { categorie: 'aime', portee: 'moi', objet: { food_id: [champignon] } },
        { categorie: 'aime', portee: 'moi' },
        { categorie: 'materiel', portee: 'foyer', objet: { valeur: 'four à pizza' } },
        { categorie: 'materiel', portee: 'foyer', objet: { food_id: champignon } },
        { categorie: 'rythme', portee: 'foyer', objet: { valeur: 'four' } },
        { categorie: 'aime', portee: 'nous', objet: { food_id: champignon } },
        { categorie: 'aime', objet: { food_id: champignon } },
        { portee: 'moi', objet: { food_id: champignon } },
      ]
      for (const charge of charges) {
        const bloc = await blocDeFait(f, sam, charge)
        const erreur = await refus(() => enregistre(sam, f, bloc))
        expect([charge, erreur.code, erreur.message]).toEqual([charge, '22023', 'ia_fait_hors_referentiel'])
      }
      const recapitulatif = await blocDeFait(f, sam, aime(champignon), { genre: 'recapitulatif' })
      expect((await refus(() => enregistre(sam, f, recapitulatif))).code).toBe('22023')
      const horsFoyer = await refus(async () => enregistre(autre, f, await blocDeFait(f, sam, aime(champignon))))
      expect(horsFoyer.code).toBe('22023')
      expect(await faitsDe(f)).toEqual([])
    })
  })

  it('`n_aime_pas` et `evite_par_gout` exigent `garde_sante = false` ; sans, ou vrai, rien n’est écrit', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const arachide = await aliment('Arachide')
      for (const categorie of ['n_aime_pas', 'evite_par_gout']) {
        for (const garde of [undefined, true, 'false', null, 0]) {
          const charge: Charge = { categorie, portee: 'moi', objet: { food_id: arachide } }
          if (garde !== undefined) charge.garde_sante = garde
          const erreur = await refus(async () => enregistre(sam, f, await blocDeFait(f, sam, charge)))
          expect([categorie, garde, erreur.code, erreur.message])
            .toEqual([categorie, garde, '22023', 'ia_fait_sans_garde_sante'])
        }
      }
      expect(await faitsDe(f)).toEqual([])
      for (const categorie of ['n_aime_pas', 'evite_par_gout']) {
        await valide(f, sam, { categorie, portee: 'moi', objet: { food_id: arachide }, garde_sante: false })
      }
      await valide(f, sam, aime(arachide, 'foyer'))
      expect((await faitsDe(f)).map(fait => fait.categorie).sort()).toEqual(['aime', 'evite_par_gout', 'n_aime_pas'])
    })
  })

  it('un fait n’a pas de sujet : le bloc de Sam n’écrit que pour Sam ou le foyer, jamais pour Léa', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const champignon = await aliment('Champignon de Paris')
      for (const cle of ['sujet', 'person_id', 'personne']) {
        const charge = { ...aime(champignon), [cle]: lea }
        const erreur = await refus(async () => enregistre(sam, f, await blocDeFait(f, sam, charge)))
        expect([cle, erreur.message]).toEqual([cle, 'ia_fait_hors_referentiel'])
      }
      const blocDeSam = await blocDeFait(f, sam, aime(champignon))
      expect((await refus(() => enregistre(lea, f, blocDeSam))).code).toBe('22023')
      expect((await enregistre(sam, f, blocDeSam)).person_id).toBe(sam)
      expect((await faitsDe(f)).map(fait => fait.person_id)).toEqual([sam])
    })
  })
})

describe('ce que lit la personne', () => {
  it('Léa lit ses faits et ceux du foyer, pas ceux « moi » de Sam ; un autre foyer ne lit rien', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const voisin = await personne(await foyer())
      const champignon = await aliment('Champignon de Paris')
      const deSam = await valide(f, sam, aime(champignon))
      const deLea = await valide(f, lea, aime(champignon))
      const commun = await valide(f, sam, { categorie: 'rythme', portee: 'foyer',
        objet: { valeur: 'cuisine_le_week_end' } })

      const lit = async (membre: string) => (await commeMembre(membre,
        'select id from public.ia_fait order by id')).rows.map(r => r.id)
      expect(await lit(lea)).toEqual([deLea.id, commun.id].sort())
      expect(await lit(sam)).toEqual([deSam.id, commun.id].sort())
      expect(await lit(voisin)).toEqual([])
      const ecrit = await refus(() => commeMembre(lea, `update public.ia_fait set valeur = 'four' where id = $1`,
        [commun.id]))
      expect(ecrit.code).toBe('42501')
    })
  })

  it('le contexte d’un tour : les 10 faits les plus récents qu’elle voit, sans identifiant ni prénom', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const long = await aliment(`Champignon ${'x'.repeat(120)}`)
      const foods = await aliments(Array.from({ length: 11 }, (_, i) => `Légume ${String(i).padStart(2, '0')}`))
      for (const [i, food] of foods.entries()) await valide(f, lea, aime(food), plus(i * JOUR))
      await valide(f, lea, aime(long), plus(20 * JOUR))
      await valide(f, sam, aime(foods[0], 'foyer'), plus(30 * JOUR))
      await valide(f, sam, naimePas(long), plus(40 * JOUR))

      const contexte = (await commeMembre(lea, 'select public.ia_lit_contexte() as c')).rows[0].c
      expect(contexte.facts_total).toBe(13)
      expect(contexte.facts).toHaveLength(10)
      expect(contexte.facts[0]).toEqual({ category: 'aime', food: 'Légume 00', value: null, scope: 'household' })
      expect(contexte.facts[1]).toEqual({ category: 'aime', food: `Champignon ${'x'.repeat(69)}`, value: null,
        scope: 'mine' })
      expect(contexte.facts.at(-1)).toEqual({ category: 'aime', food: 'Légume 03', value: null, scope: 'mine' })
      expect(contexte.facts.some((fait: { category: string }) => fait.category === 'n_aime_pas')).toBe(false)
      const texte = JSON.stringify(contexte.facts)
      for (const interdit of [f, sam, lea, 'faits-']) expect(texte).not.toContain(interdit)
    })
  })
})

describe('la correction et la suppression', () => {
  it('sans version : 428 ; périmée : 412 avec le fait courant ; la catégorie ne change jamais', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const champignon = await aliment('Champignon de Paris')
      const poireau = await aliment('Poireau')
      const fait = await valide(f, sam, naimePas(champignon))

      expect(await corrige(f, sam, fait.id, null, { food_id: poireau }, 'moi'))
        .toEqual({ issue: 'version_requise', fait: null })
      const corrigee = await corrige(f, sam, fait.id, 1, { food_id: poireau }, 'moi', plus(30 * JOUR))
      expect(corrigee.issue).toBe('corrige')
      expect(corrigee.fait).toMatchObject({ categorie: 'n_aime_pas', food_id: poireau, version: 2, person_id: sam })
      const perimee = await corrige(f, sam, fait.id, 1, { food_id: champignon }, 'moi')
      expect(perimee).toMatchObject({ issue: 'version_perimee', fait: { version: 2, food_id: poireau } })
      const horsReferentiel = await refus(() => corrige(f, sam, fait.id, 2, { valeur: 'four' }, 'moi'))
      expect(horsReferentiel.message).toBe('ia_fait_hors_referentiel')
      const portee = await refus(() => corrige(f, sam, fait.id, 2, { food_id: poireau }, 'lea'))
      expect(portee.message).toBe('ia_fait_hors_referentiel')
    })
  })

  it('le fait « moi » de Sam est introuvable pour Léa ; celui du foyer, à tous les deux', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const voisin = await personne(await foyer())
      const champignon = await aliment('Champignon de Paris')
      const deSam = await valide(f, sam, aime(champignon))
      const commun = await valide(f, sam, aime(champignon, 'foyer'))

      expect(await corrige(f, lea, deSam.id, 1, { food_id: champignon }, 'foyer'))
        .toEqual({ issue: 'fait_introuvable', fait: null })
      expect((await refus(() => corrige(f, voisin, commun.id, 1, { food_id: champignon }, 'foyer'))).code)
        .toBe('22023')
      expect(await supprime(f, lea, deSam.id)).toBe(false)
      const deLea = await corrige(f, lea, commun.id, 1, { food_id: champignon }, 'moi')
      expect(deLea.fait).toMatchObject({ person_id: lea, portee: 'moi', version: 2 })
      expect(await supprime(f, sam, commun.id)).toBe(false)
      expect(await supprime(f, lea, commun.id)).toBe(true)
      expect(await idsDe(f)).toEqual([deSam.id])
    })
  })

  it('deux corrections simultanées d’un fait du foyer : la seconde attend, puis reçoit 412', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const lea = await personne(f)
    const champignon = await aliment('Champignon de Paris')
    const poireau = await aliment('Poireau')
    const fait = await valide(f, sam, aime(champignon, 'foyer'))
    const a = await connexion(URL_PG_ADMIN)
    const b = await connexion(URL_PG_ADMIN)
    try {
      await a.query('begin')
      await b.query('begin')
      expect((await corrige(f, sam, fait.id, 1, { food_id: poireau }, 'foyer', T, a)).issue).toBe('corrige')
      const seconde = suivie(corrige(f, lea, fait.id, 1, { food_id: champignon }, 'foyer', T, b))
      await attends(300)
      expect(seconde.fini).toBe(false)
      await a.query('commit')
      expect(await seconde.p).toMatchObject({ issue: 'version_perimee', fait: { version: 2, food_id: poireau } })
    } finally {
      await a.query('rollback')
      await b.query('rollback')
      await a.end()
      await b.end()
    }
  })
})

describe('la revue à 12 mois', () => {
  it('une correction repousse la revue ; sans réponse 30 jours après, le fait est effacé', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const champignon = await aliment('Champignon de Paris')
      const ancien = await valide(f, sam, aime(champignon))
      const reconfirme = await valide(f, sam, aime(champignon, 'foyer'))
      const { fait } = await corrige(f, sam, reconfirme.id, 1, { food_id: champignon }, 'foyer', plus(100 * JOUR))
      expect(new Date(fait!.revoir_le).toISOString()).toBe('2031-06-12T10:00:00.000Z')

      const purge = async (instant: string) =>
        proprietaire()(instant, 'select private.ia_purge_les_faits()')
      await purge(plus(30 * JOUR - 1000, ancien.revoir_le))
      expect(await idsDe(f)).toEqual([ancien.id, reconfirme.id].sort())
      await purge(plus(30 * JOUR, ancien.revoir_le))
      expect(await idsDe(f)).toEqual([reconfirme.id])
    })
  })
})

describe('le plafond de 60 faits', () => {
  it('60 par personne et 60 pour le foyer ; revalider un fait passe ; changer de portée compte', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const foods = await aliments(Array.from({ length: 61 }, (_, i) => `Aliment ${i}`))
      await admin.query(
        `insert into public.ia_fait (household_id, person_id, portee, categorie, food_id, revoir_le, cree_le,
                                     modifie_le)
         select $1, p.id, case when p.id is null then 'foyer' else 'moi' end, 'aime', food, now(), now(), now()
           from unnest($2::uuid[]) food, (values ($3::uuid), (null)) p(id)`, [f, foods.slice(0, 60), sam])

      for (const portee of ['moi', 'foyer']) {
        const erreur = await refus(async () => valide(f, sam, aime(foods[60], portee)))
        expect([portee, erreur.code, erreur.message]).toEqual([portee, '22023', 'ia_fait_plafond'])
        expect((await valide(f, sam, aime(foods[0], portee))).food_id).toBe(foods[0])
      }
      const deLea = await valide(f, lea, aime(foods[60]))
      expect(deLea.person_id).toBe(lea)
      const versLeFoyer = await refus(() => corrige(f, lea, deLea.id, 1, { food_id: foods[60] }, 'foyer'))
      expect(versLeFoyer.message).toBe('ia_fait_plafond')
      expect(await faitsDe(f)).toHaveLength(121)
    })
  })

  it('deux validations simultanées au 60e fait : une seule passe', async () => {
    const f = await foyer()
    const sam = await personne(f)
    const foods = await aliments(Array.from({ length: 61 }, (_, i) => `Aliment ${i}`))
    await admin.query(
      `insert into public.ia_fait (household_id, portee, categorie, food_id, revoir_le, cree_le, modifie_le)
       select $1, 'foyer', 'aime', food, now(), now(), now() from unnest($2::uuid[]) food`, [f, foods.slice(0, 59)])
    const blocs = [await blocDeFait(f, sam, aime(foods[59], 'foyer')),
      await blocDeFait(f, sam, aime(foods[60], 'foyer'))]
    const a = await connexion(URL_PG_ADMIN)
    const b = await connexion(URL_PG_ADMIN)
    try {
      await a.query('begin')
      await b.query('begin')
      await enregistre(sam, f, blocs[0], T, a)
      const seconde = suivie(enregistre(sam, f, blocs[1], T, b).catch((erreur: Error) => erreur.message))
      await attends(300)
      expect(seconde.fini).toBe(false)
      await a.query('commit')
      expect(await seconde.p).toBe('ia_fait_plafond')
    } finally {
      await a.query('rollback')
      await b.query('rollback')
      await a.end()
      await b.end()
    }
    expect(await faitsDe(f)).toHaveLength(60)
  })
})

describe('le départ', () => {
  it('Léa part : ses faits « moi » disparaissent, ceux du foyer et ceux de Sam restent', async () => {
    await scenario(async () => {
      const f = await foyer()
      const sam = await personne(f)
      const lea = await personne(f)
      const champignon = await aliment('Champignon de Paris')
      const deSam = await valide(f, sam, aime(champignon))
      await valide(f, lea, aime(champignon))
      const commun = await valide(f, lea, aime(champignon, 'foyer'))

      await proprietaire()(T, 'select private.efface_l_ia_de($1)', [lea])
      expect(await idsDe(f)).toEqual([deSam.id, commun.id].sort())
      await valide(f, lea, aime(champignon))
      const { rows } = await commeMembre(lea, 'select issue from public.quitte_le_foyer()')
      expect(rows[0].issue).not.toBe('aucun_foyer')
      expect(await idsDe(f)).toEqual([deSam.id, commun.id].sort())
    })
  })
})
