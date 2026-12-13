/**
 * Valider un bloc de l'assistant (migration 0326) : `public.ia_valide_le_bloc`, appelée par la personne sous sa propre
 * session, relit la charge du serveur et l'écrit (`note_un_repas` pour un récapitulatif, le fait pour un bloc `fait`) ;
 * le bloc ne passe `valide` qu'après une écriture réussie ; un repas qui a changé est rendu, jamais levé.
 *
 * Chaque scénario joue dans une transaction annulée, le mardi 4 mars 2030 à 19 h 30 de Paris : la pile locale sert à
 * d'autres bancs. Seuls les scénarios à deux sessions valident leurs lignes, retirées avec le foyer à la fin.
 */
import { createHash, randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { attends, connexion, suivie, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

const ROLES = ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']
const T = '2030-03-04T18:30:00Z'
const AUJOURDHUI = '2030-03-04'
const MINUIT = '2030-03-04T23:00:00Z'

type Charge = Record<string, unknown>
type Bloc = {
  id: string, version: number, etat: string, valide_possible: boolean, a_recomposer: string | null,
  resultat: Record<string, unknown> | null
}
type Reponse = { issue: string, replay?: boolean, conclusion?: boolean, bloc?: Bloc }
type Monde = { f: string, sam: string, lea: string, skyr: string, lasagnes: string, soir: string }

const empreinte = (texte: string): string => createHash('sha256').update(texte).digest('hex')

async function personne(foyerId: string, client = admin): Promise<string> {
  const id = randomUUID()
  await client.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await client.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `valide-${id.slice(0, 6)}`])
  return id
}

/** Sam et Léa, un skyr du foyer et, ce soir, les lasagnes prévues pour Sam. */
async function monde(client = admin): Promise<Monde> {
  const f = randomUUID()
  await client.query('insert into public.household (id, name) values ($1, $2)', [f, `valide-${f.slice(0, 8)}`])
  foyers.push(f)
  const sam = await personne(f, client)
  const lea = await personne(f, client)
  const skyr = (await client.query(
    `insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite_g)
     values ($1, 'Skyr', 60, 10, 150) returning id`, [f])).rows[0].id
  const lasagnes = await part(f, client)
  const soir = (await client.query(
    `insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
     values ($1, $2, $3, 'diner', 'prevu', $4) returning id`, [f, sam, AUJOURDHUI, lasagnes])).rows[0].id
  return { f, sam, lea, skyr, lasagnes, soir }
}

async function part(f: string, client = admin): Promise<string> {
  return (await client.query(
    `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state,
                                 cooked_on, expires_at)
     values ($1, 'Lasagnes', 340, 480, 31.3, 5, 40, 15, 'frigo', 'au_frais', '2030-03-03', '2030-03-07')
     returning id`, [f])).rows[0].id
}

const ligne = (champs: Charge): Charge => ({
  id: randomUUID(), mark: 'compris', quantity: null, kcal: null, protein_g: null, source: null, food_id: null,
  question: null, already_noted: false, ...champs,
})

/** Le récapitulatif que compose `noter_repas` : le plat prévu, le skyr du foyer et une pomme estimée. */
const recapitulatif = (m: Monde, cible: Charge = {}, lignes?: Charge[]): Charge => ({
  target: { day: AUJOURDHUI, meal: 'dinner', portion_id: m.lasagnes, ...cible },
  lines: lignes ?? [
    ligne({ label: 'Les lasagnes', source: 'plat_prevu', quantity: { value: 1, unit: 'portion' }, kcal: 480,
      protein_g: 31.3 }),
    ligne({ label: 'Un skyr', source: 'foyer', food_id: m.skyr, quantity: { value: 150, unit: 'g' }, kcal: 90,
      protein_g: 15 }),
    ligne({ label: 'Une pomme', mark: 'estime', source: 'modele', quantity: { value: 1, unit: 'piece' }, kcal: 80,
      protein_g: 0.4 }),
  ],
  total: { kcal: 650, protein_g: 46.7, estimated: true }, missing: 0, can_validate: true, question: null,
})

type Proposition = { genre?: string, validePossible?: boolean, attente?: boolean, client?: pg.Client }

/**
 * Un bloc proposé par un tour de l'assistant, comme l'API l'écrit (`popote_api`) ; le tour fermé, le fil attend la
 * validation (`attente: false` : le tour reste en cours, il tient le fil).
 */
async function propose(f: string, p: string, charge: Charge,
  { genre = 'recapitulatif', validePossible = true, attente = true, client = admin }: Proposition = {},
): Promise<{ fil: string, bloc: string, jeton: string }> {
  const appel = async (requete: string, parametres: unknown[]) => {
    await client.query(`select set_config('popote.maintenant', $1, true)`, [T])
    await client.query('set local role popote_api')
    const { rows } = await client.query(requete, parametres)
    await client.query('reset role')
    return rows[0]
  }
  const fil = (await appel('select private.ia_cree_le_fil($1, $2) as id', [f, p])).id
  const tour = randomUUID()
  const { jeton } = await appel('select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
    [f, p, fil, tour, empreinte(tour), 'Note mon dîner'])
  const { bloc } = await appel('select private.ia_cree_le_bloc($1, $2, $3, $4, $5, $6, $7) as bloc',
    [f, p, fil, jeton, genre, JSON.stringify(charge), validePossible])
  if (attente) {
    await appel(`select private.ia_ferme_le_tour($1, $2, $3, $4, $5, 'fini', 'bloc', '{}', gen_random_uuid())`,
      [f, p, fil, jeton, tour])
  }
  return { fil, bloc: bloc.id, jeton }
}

type Validation = { action?: string, instant?: string, client?: pg.Client, today?: [string | null, string | null] }

/** La validation telle que la route l'appelle : rôle `authenticated`, `auth.uid()` = la personne. */
async function valide(p: string, fil: string, bloc: string, version: number,
  { action = 'valider', instant = T, client = admin, today = [AUJOURDHUI, 'diner'] }: Validation = {},
): Promise<Reponse> {
  await client.query(`select set_config('popote.maintenant', $1, true), set_config('request.jwt.claims', $2, true)`,
    [instant, JSON.stringify({ sub: p, role: 'authenticated' })])
  await client.query('set local role authenticated')
  // Une erreur laisse le rôle à l'annulation du point de sauvegarde (`refus`) : un `reset` la masquerait.
  const { rows } = await client.query('select public.ia_valide_le_bloc($1, $2, $3, $4, $5, $6) as r',
    [fil, bloc, version, action, ...today])
  await client.query('reset role')
  return rows[0].r
}

const blocEnBase = async (id: string, client = admin): Promise<Bloc> =>
  (await client.query('select * from public.ia_bloc where id = $1', [id])).rows[0]
const etatDuFil = async (id: string): Promise<string> =>
  (await admin.query('select etat from public.ia_fil where id = $1', [id])).rows[0].etat
const saisies = async (p: string, client = admin): Promise<{ id: string }[]> =>
  (await client.query('select id from public.meal_entry where person_id = $1', [p])).rows
const caseDuSoir = async (id: string): Promise<string> =>
  (await admin.query('select state from public.meal_slot where id = $1', [id])).rows[0].state

async function scenario(corps: () => Promise<void>): Promise<void> {
  await admin.query('begin')
  try {
    await corps()
  } finally {
    await admin.query('rollback')
  }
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

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les droits', () => {
  it('`authenticated` seul exécute la validation ; la traduction des lignes n’est à aucun rôle', async () => {
    const fonctions: [string, string[]][] = [
      ['public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)', ['authenticated']],
      ['private.ia_lignes_du_recapitulatif(jsonb)', []],
    ]
    for (const [fonction, admis] of fonctions) {
      for (const role of ROLES) {
        const { rows } = await admin.query(`select has_function_privilege($1, $2, 'execute') as ok`, [role, fonction])
        expect([fonction, role, rows[0].ok]).toEqual([fonction, role, admis.includes(role)])
      }
    }
  })
})

describe('valider un récapitulatif', () => {
  it('écrit le repas montré sous l’identifiant du bloc, puis passe le bloc `valide` et le fil `conclusion_due`',
    async () => {
      await scenario(async () => {
        const m = await monde()
        const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))

        const r = await valide(m.sam, fil, bloc, 1)

        expect(r).toMatchObject({ issue: 'valide', replay: false, conclusion: true,
          bloc: { id: bloc, version: 1, etat: 'valide' } })
        expect(r.bloc!.resultat).toMatchObject({ status: 'ok', replay: false, outcome: 'done',
          entry: { id: bloc, kind: 'meal', day: AUJOURDHUI, meal: 'dinner' },
          lines: [{ result: 'noted' }, { result: 'noted' }, { result: 'noted' }],
          today: { journey: { goals_set: expect.any(Boolean) } } })
        expect(await saisies(m.sam)).toEqual([{ id: bloc }])
        expect(await caseDuSoir(m.soir)).toBe('mange')
        const { rows: extras } = await admin.query(
          `select x.label, x.kcal::float as kcal, x.protein_g::float as protein_g, x.grams::float as grams, l.estimated
             from public.meal_entry_line l join public.meal_extra x on x.id = l.extra_id
            where l.entry_id = $1 order by l.item_index`, [bloc])
        expect(extras).toMatchObject([
          { kcal: 90, protein_g: 15, grams: 150, estimated: false },
          { label: 'Une pomme', kcal: 80, protein_g: 0.4, grams: null, estimated: true },
        ])
        expect(await blocEnBase(bloc)).toMatchObject({ etat: 'valide', resultat: r.bloc!.resultat })
        expect(await etatDuFil(fil)).toBe('conclusion_due')
      })
    })

  it('rejouée, rend ce qui a été écrit sans rien écrire ni conclure de nouveau', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))
      const premiere = await valide(m.sam, fil, bloc, 1)
      await admin.query(`update public.ia_fil set etat = 'libre', bail_jusqu_a = null where id = $1`, [fil])

      const rejeu = await valide(m.sam, fil, bloc, 1)

      expect(rejeu).toMatchObject({ issue: 'valide', replay: true, conclusion: false })
      expect(rejeu.bloc!.resultat).toEqual(premiere.bloc!.resultat)
      expect(await saisies(m.sam)).toEqual([{ id: bloc }])
      expect(await etatDuFil(fil)).toBe('libre')
    })
  })

  it('une ligne à préciser : `bloc_incomplet`, rien d’écrit, le bloc attend toujours', async () => {
    await scenario(async () => {
      const m = await monde()
      const lignes = [ligne({ label: 'Du riz', mark: 'a_preciser', question: { text: 'Combien ?', answers: [] } })]
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m, {}, lignes), { validePossible: false })

      expect(await valide(m.sam, fil, bloc, 1)).toMatchObject({ issue: 'bloc_incomplet', bloc: { etat: 'attente' } })
      expect(await saisies(m.sam)).toEqual([])
      expect(await etatDuFil(fil)).toBe('attente_validation')
    })
  })

  it('une écriture qui lève annule tout : le bloc reste en attente à sa version, rien n’est écrit', async () => {
    await scenario(async () => {
      const m = await monde()
      // Une charge que le serveur n'aurait pas dû composer : une ligne sans valeurs, dite validable.
      const lignes = [ligne({ label: 'Du riz', mark: 'estime', source: 'modele' })]
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m, {}, lignes))

      const erreur = await refus(() => valide(m.sam, fil, bloc, 1))

      expect([erreur.code, erreur.message]).toEqual(['P0001', 'ia_recapitulatif_refuse: donnees_invalides'])
      expect(await blocEnBase(bloc)).toMatchObject({ version: 1, etat: 'attente', resultat: null })
      expect(await saisies(m.sam)).toEqual([])
      expect(await etatDuFil(fil)).toBe('attente_validation')
    })
  })

  it('le repas a changé : rien d’écrit, le bloc passe à la version suivante `a_recomposer` et ne se valide plus',
    async () => {
      await scenario(async () => {
        const m = await monde()
        const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))
        await admin.query('update public.meal_slot set portion_id = $2 where id = $1', [m.soir, await part(m.f)])

        const r = await valide(m.sam, fil, bloc, 1)

        expect(r).toMatchObject({ issue: 'a_recomposer',
          bloc: { version: 2, etat: 'attente', valide_possible: false, a_recomposer: 'repas_change' } })
        expect(await saisies(m.sam)).toEqual([])
        expect(await etatDuFil(fil)).toBe('attente_validation')
        expect(await valide(m.sam, fil, bloc, 2)).toMatchObject({ issue: 'a_recomposer', bloc: { version: 2 } })
        expect(await valide(m.sam, fil, bloc, 1)).toMatchObject({ issue: 'bloc_version_perimee',
          bloc: { version: 2 } })
        expect(await valide(m.sam, fil, bloc, 2, { action: 'abandonner' })).toMatchObject({ issue: 'abandonne' })
        expect(await saisies(m.sam)).toEqual([])
      })
    })

  it('une cible sortie de la semaine : `moment_change`, à recomposer', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m, { day: '2030-02-24', portion_id: null }, [
        ligne({ label: 'Une pomme', mark: 'estime', source: 'modele', kcal: 80, protein_g: 0.4 }),
      ]))

      expect(await valide(m.sam, fil, bloc, 1)).toMatchObject({ issue: 'a_recomposer',
        bloc: { version: 2, a_recomposer: 'moment_change' } })
      expect(await saisies(m.sam)).toEqual([])
    })
  })
})

describe('ce que la validation refuse', () => {
  it('une version périmée, un bloc échu à minuit, un bloc déjà traité : rendus avec le bloc, rien d’écrit',
    async () => {
      await scenario(async () => {
        const m = await monde()
        const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))

        expect(await valide(m.sam, fil, bloc, 2)).toMatchObject({ issue: 'bloc_version_perimee',
          bloc: { version: 1, etat: 'attente' } })
        expect(await valide(m.sam, fil, bloc, 1, { instant: MINUIT })).toMatchObject({ issue: 'bloc_expire',
          bloc: { etat: 'expire' } })
        expect(await valide(m.sam, fil, bloc, 1, { action: 'abandonner' })).toMatchObject({ issue: 'bloc_expire' })
        expect(await saisies(m.sam)).toEqual([])

        const second = await propose(m.f, m.sam, recapitulatif(m))
        await valide(m.sam, second.fil, second.bloc, 1, { action: 'abandonner' })
        expect(await valide(m.sam, second.fil, second.bloc, 1)).toMatchObject({ issue: 'bloc_deja_traite',
          bloc: { etat: 'abandonne' } })
        expect(await saisies(m.sam)).toEqual([])
      })
    })

  it('l’identifiant du bloc déjà pris par une autre saisie : `bloc_deja_traite`, rien d’écrit de plus', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))
      // La personne a noté, sous l'identifiant du bloc qu'elle peut lire, autre chose que le récapitulatif.
      await admin.query(`select set_config('request.jwt.claims', $1, true)`,
        [JSON.stringify({ sub: m.sam, role: 'authenticated' })])
      await admin.query('set local role authenticated')
      const { rows: [direct] } = await admin.query(`select public.note_un_repas($1, $2, 'diner', $2, 'diner', null,
          '[{"type": "free", "label": "Un œuf", "kcal": 70, "protein_g": 6, "grams": null, "estimated": false}]') as r`, [bloc, AUJOURDHUI])
      await admin.query('reset role')
      expect(direct.r).toMatchObject({ status: 'ok' })

      expect(await valide(m.sam, fil, bloc, 1)).toMatchObject({ issue: 'bloc_deja_traite',
        bloc: { version: 1, etat: 'attente' } })
      expect(await blocEnBase(bloc)).toMatchObject({ version: 1, etat: 'attente', resultat: null })
      expect(await saisies(m.sam)).toEqual([{ id: bloc }])
      expect(await etatDuFil(fil)).toBe('attente_validation')
    })
  })

  it('le bloc d’une autre personne, même du foyer, ou d’un autre fil : `bloc_introuvable`, sans le bloc', async () => {
    await scenario(async () => {
      const m = await monde()
      const deSam = await propose(m.f, m.sam, recapitulatif(m))
      const deLea = await propose(m.f, m.lea, { cible: 'autre' }, { genre: 'navigation' })

      for (const [qui, fil] of [[m.lea, deSam.fil], [m.lea, deLea.fil], [m.sam, deLea.fil], [m.sam, randomUUID()]]) {
        expect(await valide(qui, fil, deSam.bloc, 1)).toEqual({ issue: 'bloc_introuvable' })
      }
      expect(await blocEnBase(deSam.bloc)).toMatchObject({ etat: 'attente' })
      expect(await saisies(m.sam)).toEqual([])
    })
  })

  it('une action hors liste ou un moment illisible lèvent `22023`', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))
      const essais: Validation[] = [
        { action: 'forcer' }, { today: [null, 'diner'] }, { today: [AUJOURDHUI, 'gouter'] },
      ]
      for (const essai of essais) {
        const erreur = await refus(() => valide(m.sam, fil, bloc, 1, essai))
        expect(erreur.code).toBe('22023')
      }
      expect(await blocEnBase(bloc)).toMatchObject({ etat: 'attente' })
    })
  })

  it('un bloc `dosage`, que ce plan ne valide pas, lève `22023` sans rien écrire', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, {}, { genre: 'dosage' })
      const erreur = await refus(() => valide(m.sam, fil, bloc, 1))
      expect([erreur.code, erreur.message]).toEqual(['22023', 'ia_genre_non_validable: dosage'])
      expect(await blocEnBase(bloc)).toMatchObject({ etat: 'attente', version: 1 })
      expect(await etatDuFil(fil)).toBe('attente_validation')
    })
  })
})

describe('les autres genres et l’abandon', () => {
  it('un bloc `fait` écrit le fait, jamais un repas ; un bloc `navigation` n’écrit rien', async () => {
    await scenario(async () => {
      const m = await monde()
      const food = randomUUID()
      await admin.query(`insert into public.food (id, source, source_code, name) values ($1, 'ciqual', $2, 'Kiwi')`,
        [food, `valide-${food}`])
      const fait = await propose(m.f, m.sam, { categorie: 'aime', portee: 'moi', objet: { food_id: food } },
        { genre: 'fait' })

      const r = await valide(m.sam, fait.fil, fait.bloc, 1)

      expect(r).toMatchObject({ issue: 'valide', bloc: { resultat: { status: 'ok',
        fait: { person_id: m.sam, categorie: 'aime', food_id: food } } } })
      expect(await saisies(m.sam)).toEqual([])

      const navigation = await propose(m.f, m.sam, { ecran: 'semaine' }, { genre: 'navigation' })
      expect(await valide(m.sam, navigation.fil, navigation.bloc, 1)).toMatchObject({ issue: 'valide',
        conclusion: true, bloc: { resultat: { status: 'ok' } } })
      const { rows } = await admin.query('select count(*)::int as n from public.ia_fait where household_id = $1',
        [m.f])
      expect(rows[0].n).toBe(1)
    })
  })

  it('abandonner n’écrit rien et demande la conclusion du fil', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m))

      expect(await valide(m.sam, fil, bloc, 1, { action: 'abandonner' })).toMatchObject({ issue: 'abandonne',
        conclusion: true, bloc: { etat: 'abandonne', resultat: null } })
      expect(await saisies(m.sam)).toEqual([])
      expect(await caseDuSoir(m.soir)).toBe('prevu')
      expect(await etatDuFil(fil)).toBe('conclusion_due')
    })
  })

  it('un tour en cours garde le fil : la validation écrit sans demander de conclusion', async () => {
    await scenario(async () => {
      const m = await monde()
      const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m), { attente: false })

      expect(await valide(m.sam, fil, bloc, 1)).toMatchObject({ issue: 'valide', conclusion: false })
      expect(await etatDuFil(fil)).toBe('en_cours')
      expect(await saisies(m.sam)).toEqual([{ id: bloc }])
    })
  })
})

describe('deux sessions', () => {
  async function deuxSessions(corps: (a: pg.Client, b: pg.Client) => Promise<void>): Promise<void> {
    const a = await connexion(URL_PG_ADMIN)
    const b = await connexion(URL_PG_ADMIN)
    try {
      await corps(a, b)
    } finally {
      await a.query('rollback').catch(() => undefined)
      await b.query('rollback').catch(() => undefined)
      await a.end()
      await b.end()
    }
  }

  /** Un monde et un bloc validés, que les deux sessions voient. */
  async function propositionValidee(a: pg.Client): Promise<Monde & { fil: string, bloc: string }> {
    await a.query('begin')
    const m = await monde(a)
    const { fil, bloc } = await propose(m.f, m.sam, recapitulatif(m), { client: a })
    await a.query('commit')
    return { ...m, fil, bloc }
  }

  it('deux validations simultanées : la seconde attend le fil, puis rejoue ; une seule écriture', async () => {
    await deuxSessions(async (a, b) => {
      const m = await propositionValidee(a)
      await a.query('begin')
      await b.query('begin')
      expect((await valide(m.sam, m.fil, m.bloc, 1, { client: a })).issue).toBe('valide')
      const seconde = suivie(valide(m.sam, m.fil, m.bloc, 1, { client: b }))
      await attends(300)
      expect(seconde.fini).toBe(false)
      await a.query('commit')
      expect(await seconde.p).toMatchObject({ issue: 'valide', replay: true })
      await b.query('commit')
      expect(await saisies(m.sam)).toEqual([{ id: m.bloc }])
    })
  })

  it('un nouveau message qui remplace le bloc pendant la validation : le fil d’abord, sans interblocage',
    async () => {
      await deuxSessions(async (a, b) => {
        const m = await propositionValidee(a)
        await a.query('begin')
        await a.query(`select set_config('popote.maintenant', $1, true)`, [T])
        await a.query('set local role popote_api')
        const tour = randomUUID()
        const { jeton } = (await a.query('select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
          [m.f, m.sam, m.fil, tour, empreinte(tour), 'Autre chose'])).rows[0]
        await b.query('begin')
        const validation = suivie(valide(m.sam, m.fil, m.bloc, 1, { client: b }))
        await attends(300)
        expect(validation.fini).toBe(false)
        // Le tour remplace le bloc en attente : il prend ce bloc, que la validation ne doit pas tenir.
        await a.query(`select private.ia_cree_le_bloc($1, $2, $3, $4, 'recapitulatif', '{}', true)`,
          [m.f, m.sam, m.fil, jeton])
        await a.query('commit')

        expect(await validation.p).toMatchObject({ issue: 'bloc_deja_traite', bloc: { etat: 'abandonne' } })
        await b.query('commit')
        expect(await saisies(m.sam)).toEqual([])
      })
    })

  it('la validation d’abord : le nouveau message attend le fil, puis le trouve à conclure', async () => {
    await deuxSessions(async (a, b) => {
      const m = await propositionValidee(a)
      await a.query('begin')
      expect((await valide(m.sam, m.fil, m.bloc, 1, { client: a })).conclusion).toBe(true)
      await b.query('begin')
      await b.query(`select set_config('popote.maintenant', $1, true)`, [T])
      await b.query('set local role popote_api')
      const tour = randomUUID()
      const message = suivie(b.query('select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
        [m.f, m.sam, m.fil, tour, empreinte(tour), 'Et demain ?']))
      await attends(300)
      expect(message.fini).toBe(false)
      await a.query('commit')

      // La conclusion tient le fil 30 secondes : le message attend son tour.
      expect((await message.p).rows[0].issue).toBe('fil_occupe')
      await b.query('commit')
      expect(await saisies(m.sam)).toEqual([{ id: m.bloc }])
    })
  })
})
